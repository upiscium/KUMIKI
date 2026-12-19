"""Tests for `update-once` (#604), with a fake gh/git runner that also follows labels, comments and the head."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_lock as lock  # noqa: E402
import kagari_mvi_request as rq  # noqa: E402
import kagari_mvi_slots as slots  # noqa: E402
import kagari_mvi_update_pr as up  # noqa: E402
from kagari_mvi_testkit import REVIEW_BODY, FakeRunner, issue, stream  # noqa: E402

BODY = REVIEW_BODY + "\n### テストコマンド\n```sh\npython3 -m unittest\n```\n"
PASSING = "AC1: PASS — greet.py:1\nAC2: PASS — test_greet.py:3\nTESTS: PASS — test_greet checks AC1"
FAILING = PASSING.replace("AC2: PASS", "AC2: FAIL")
TEST_FAIL = {".verify python3 -m unittest 1800": "FAILED (failures=1)\nlast line of output"}
PURPOSES = "テストの目的（Claude の申告。合否には使わない）：\n\n```\ntests:\n- test_greet: greet (AC1)\n```"
OLD_REPORT = (mvi.TEST_REPORT_PREFIX + "\n- tested commit: `0a1b11`\n- test command: `t`\n- exit code: 0\n\n```\nok\n```\n\n"
              + PURPOSES)
OLD_REQUEST = rq.MARK % "0a1b11" + "\nkagari-mvi: 承認依頼（old）"
READY = {"data": {"markPullRequestReadyForReview": {"pullRequest": {"isDraft": False}}}}
HUMAN = "alice\talice@example.com"
RUNNER = "kagari-mvi\tkagari-mvi@localhost"


class UpdateRunner(FakeRunner):
    """PR #70 of Issue 7. A push moves the head to 0c2d22 and makes the PR `clean`; labels and comments stick."""

    def __init__(self, states=("clean",), labels=(mvi.APPROVED, mvi.IMPLEMENTED), fail=None, text=PASSING, draft=True,
                 behind_by=2, compare=None):
        # Like an unprotected repository: `mergeable_state` stays `clean` although the base is ahead (#608).
        self.compare = compare if compare is not None else {"status": "diverged", "ahead_by": 1, "behind_by": behind_by}
        self.issue = issue(7, list(labels))
        self.issue["body"] = BODY
        self.states = list(states)
        self.pr = {"number": 70, "node_id": "PR_n70", "draft": draft, "head": {"sha": "0a1b11", "ref": "kagari/issue-7"},
                   "base": {"ref": "main", "sha": "base123", "repo": {"default_branch": "main"}}}
        self.comments = [{"id": 1, "user": {"login": "runner"}, "body": OLD_REPORT},
                         {"id": 5, "user": {"login": "runner"}, "body": OLD_REQUEST}]
        self.pr_reads = 0
        super().__init__({
            ("GET", "repos/o/r/issues?"): [self.issue], ("GET", "repos/o/r/pulls?"): [{"number": 70}],
            ("DIFF", "repos/o/r/pulls/70"): "+def greet(): ...\n", ("GET", "repos/o/r/pulls/70"): self.pr,
            ("GET", "user"): {"login": "runner"}, ("GET", "repos/o/r/compare/"): self.compare, ("POST", "graphql"): READY,
            ("GET", "repos/o/r/issues/70/comments"): self.comments}, fail=fail,
            outputs={"stream-json": stream(text), "rev-parse origin/kagari/issue-7": "0a1b11\n",
                     "rev-parse HEAD": "0c2d22\n", "log --format": ""})

    def __call__(self, args, cwd=None, input=None, timeout=None):
        if list(args[:2]) == ["gh", "api"] and args[6] == "repos/o/r/pulls/70" and args[3] == "GET":
            self.pr_reads += 1
            self.pr["mergeable_state"] = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        result = super().__call__(args, cwd, input, timeout)
        joined = " ".join(args)
        if "push origin" in joined:
            self.pr["head"]["sha"], self.states[:] = "0c2d22", ["clean"]
            if isinstance(self.compare, dict):
                self.compare.update(status="ahead", behind_by=0)
        if list(args[:2]) == ["gh", "api"] and input:
            body, path = json.loads(input), args[6]
            if path == "repos/o/r/issues/7/labels":
                self.issue["labels"] += [{"name": n} for n in body["labels"]]
            if path == "repos/o/r/issues/70/comments":
                self.comments.append({"id": 100 + len(self.comments), "user": {"login": "runner"}, "body": body["body"]})
        if list(args[:2]) == ["gh", "api"] and args[3] == "DELETE":
            self.issue["labels"] = [x for x in self.issue["labels"] if x["name"] != args[6].rsplit("/", 1)[1]]
        return result

    def commands(self, word):
        return [" ".join(args) for args, _, _ in self.calls if args[0] == "git" and word in args]

    def issue_comments(self):
        return [b["body"] for b in self.api_calls("POST", "repos/o/r/issues/7/comments")]

    def pr_comments(self):
        return [b["body"] for b in self.api_calls("POST", "repos/o/r/issues/70/comments")]


class UpdateCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workdir = tmp.name

    def update(self, runner=None, times=1, **kwargs):
        runner = runner or UpdateRunner(**kwargs)
        self.logs = []
        worker = mvi.Worker("o/r", run=runner, log=self.logs.append)
        worker.slots_path = os.path.join(self.workdir, "no-slots")  # missing file: one slot
        with mock.patch.object(up.time, "sleep") as sleep:
            codes = [worker.update_once(self.workdir) for _ in range(times)]
        runner.sleep = sleep
        return codes[-1], runner


class BehindTest(UpdateCase):
    def test_behind_merges_tests_pushes_then_reviews_and_rewrites_the_old_request(self):  # AC1
        code, runner = self.update()
        self.assertEqual(code, 0)
        merge, test, push = (runner.commands("merge"), [c for c in map(" ".join, (a for a, _, _ in runner.calls))
                                                       if ".verify python3 -m unittest" in c],
                             runner.commands("push"))
        self.assertEqual((len(merge), len(test), len(push)), (1, 1, 1))
        order = [" ".join(a) for a, _, _ in runner.calls]
        self.assertLess(order.index(merge[0]), order.index(test[0]))
        self.assertLess(order.index(test[0]), order.index(push[0]))
        self.assertIn("user.name=kagari-mvi", merge[0])
        self.assertTrue(merge[0].endswith("origin/main"))
        request = [c["body"] for c in runner.comments if rq.request_head(c["body"]) == "0c2d22"]
        self.assertEqual(len(request), 1)  # a request for the new head
        patched = runner.api_calls("PATCH", "repos/o/r/issues/comments/5")
        self.assertEqual(len(patched), 1)
        self.assertTrue(rq.is_stale(patched[0]["body"]))  # the old one is rewritten
        self.assertIn("0c2d22", patched[0]["body"])
        report = [b for b in runner.pr_comments() if b.startswith(mvi.TEST_REPORT_PREFIX)]
        self.assertIn("tested commit: `0c2d22`", report[0])
        self.assertIn("test_greet: greet (AC1)", report[0])  # the earlier declared purposes are carried over
        self.assertIn("reviewed head: `0c2d22`", " ".join(runner.pr_comments()))
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.RUNNING, mvi.REVIEWED])
        self.assertNotIn(mvi.BLOCKED, runner.added_labels())

    def test_the_merge_uses_neither_rebase_nor_a_forced_push(self):  # AC2
        _, runner = self.update()
        merge, push = runner.commands("merge")[0], runner.commands("push")[0]
        self.assertIn("merge --no-ff", merge)
        self.assertTrue(push.endswith("push origin refs/heads/kagari/issue-7"))
        for command in map(" ".join, (a for a, _, _ in runner.calls)):
            self.assertNotIn("rebase", command)
            self.assertNotIn("--force", command)
            self.assertNotIn("--force-with-lease", command)
            if command.startswith("git") and "checkout" not in command:  # the runner's own test checkout is `checkout -f` of a fresh directory
                self.assertNotIn(" -f ", command)
            self.assertNotIn("+refs", command)
            if " push " in command:
                self.assertNotIn("--delete", command)

    def test_a_failing_test_pushes_nothing_and_blocks_as_technical(self):  # AC3
        code, runner = self.update(fail=TEST_FAIL)
        self.assertEqual(code, 1)
        self.assertEqual(runner.commands("push"), [])
        self.assertIn(mvi.BLOCKED, runner.added_labels())
        body = runner.issue_comments()[0]
        self.assertIn("blocked [TECHNICAL]", body)
        self.assertIn("PR のブランチは変えていない", body)
        self.assertIn("last line of output", body)
        self.assertNotIn(mvi.REVIEWED, runner.added_labels())

    def test_the_same_failure_is_not_repeated_every_cycle(self):  # AC3, 冪等
        _, runner = self.update(fail=TEST_FAIL, times=3)
        self.assertEqual(len(runner.commands("merge")), 1)
        self.assertEqual(len(runner.issue_comments()), 1)

    def test_a_merge_that_conflicts_after_behind_is_handled_as_a_conflict(self):  # AC4
        code, runner = self.update(fail={"merge --no-ff": "CONFLICT (content): Merge conflict in a.py\nAutomatic merge failed",
                                         "merge-tree": "TREE\na.py\n"})
        self.assertEqual(code, 1)
        self.assertEqual(runner.commands("push"), [])
        self.assertTrue(runner.commands("--abort"))
        self.assertIn("blocked [HUMAN_DECISION]", runner.issue_comments()[0])
        self.assertIn("- `a.py`", runner.issue_comments()[0])

    def test_a_clean_pr_is_left_alone_and_an_updated_one_is_left_alone_next_cycle(self):  # AC9
        code, runner = self.update(behind_by=0)
        self.assertEqual(code, 0)
        self.assertEqual((runner.commands("merge"), runner.added_labels(), runner.pr_comments()), ([], [], []))
        code, runner = self.update(times=3)  # behind_by 2 once, then the push made it 0
        self.assertEqual(code, 0)
        self.assertEqual(len(runner.commands("merge")), 1)
        self.assertEqual(len(runner.commands("push")), 1)
        self.assertEqual(len([c for c in runner.pr_comments() if c.startswith("kagari-mvi: independent review")]), 1)

    def test_a_ready_pr_is_not_sent_back_to_draft_when_the_new_review_fails(self):  # AC10
        code, runner = self.update(text=FAILING, draft=False)
        self.assertEqual(code, 0)
        self.assertEqual(len(runner.commands("push")), 1)
        self.assertEqual([a for a, _, _ in runner.calls if "graphql" in a], [])  # neither marked nor converted
        self.assertEqual(runner.api_calls("PATCH", "repos/o/r/pulls"), [])
        review = [b for b in runner.pr_comments() if b.startswith("kagari-mvi: independent review")]
        self.assertIn("not PASS: 1 of 2", review[0])
        self.assertIn("ready for review: no", review[0])
        self.assertEqual([b for b in runner.pr_comments() if rq.request_head(b)], [])
        self.assertIn(mvi.REVIEWED, runner.added_labels())


class DirtyTest(UpdateCase):
    CONFLICT = {"merge-tree": "0123abc\nREADME.md\nsrc/a.py\n"}

    def test_dirty_blocks_for_a_human_names_the_files_and_starts_no_agent(self):  # AC4
        code, runner = self.update(states=("dirty",), fail=self.CONFLICT)
        self.assertEqual(code, 1)
        body = runner.issue_comments()[0]
        self.assertIn("blocked [HUMAN_DECISION]", body)
        self.assertIn("- `README.md`", body)
        self.assertIn("- `src/a.py`", body)
        self.assertIn("Next: 競合を解消するか、PR を閉じてブランチを消し、Issue を作り直す", body)
        self.assertIn(mvi.BLOCKED, runner.added_labels())
        joined = [" ".join(a) for a, _, _ in runner.calls]
        self.assertFalse([c for c in joined if "stream-json" in c or "claude" in c])  # no agent
        self.assertEqual((runner.commands("merge"), runner.commands("push"), runner.commands("worktree")), ([], [], []))
        merge_tree = runner.commands("merge-tree")[0]
        self.assertIn("--write-tree --name-only", merge_tree)

    def test_a_blocked_pr_is_not_commented_again_in_later_cycles(self):  # AC5
        _, runner = self.update(states=("dirty",), fail=self.CONFLICT, times=3)
        self.assertEqual(len(runner.issue_comments()), 1)
        _, once = self.update(states=("dirty",), fail=self.CONFLICT)
        self.assertEqual(runner.pr_reads, once.pr_reads)  # cycles 2 and 3 did not even read the PR
        _, again = self.update(states=("dirty",), labels=(mvi.APPROVED, mvi.IMPLEMENTED, mvi.BLOCKED))
        self.assertEqual((again.pr_reads, again.issue_comments(), again.added_labels()), (0, [], []))

    def test_unlisted_conflicts_are_said_not_guessed(self):
        _, runner = self.update(states=("dirty",), fail={"fetch": "network down"})
        self.assertIn("could not be determined", runner.issue_comments()[0])


class SkipTest(UpdateCase):
    def test_a_branch_with_someone_elses_commit_is_not_updated(self):  # AC6
        for log in (HUMAN, RUNNER + "\n" + HUMAN, "kagari-mvi\tother@example.com"):
            runner = UpdateRunner()
            runner.outputs["log --format"] = log
            code, runner = self.update(runner)
            self.assertEqual(code, 0, log)
            for word in ("merge", "push", "worktree"):
                self.assertEqual(runner.commands(word), [], log)
            self.assertEqual((runner.added_labels(), runner.pr_comments(), runner.issue_comments()), ([], [], []))
        runner = UpdateRunner()
        runner.outputs["log --format"] = RUNNER + "\n" + RUNNER  # only the runner's: updated
        self.assertEqual(len(self.update(runner)[1].commands("merge")), 1)

    def test_unknown_is_read_again_and_then_skipped(self):  # AC7
        code, runner = self.update(states=("unknown",))
        self.assertEqual(code, 0)
        self.assertEqual(runner.pr_reads, 1 + up.UNKNOWN_RETRIES)
        self.assertEqual([c.args for c in runner.sleep.call_args_list], [(up.UNKNOWN_WAIT,)] * up.UNKNOWN_RETRIES)
        self.assertEqual((runner.commands("merge"), runner.added_labels(), runner.issue_comments()), ([], [], []))

    def test_unknown_that_settles_is_used(self):  # AC7
        code, runner = self.update(states=("unknown", "unknown", "clean"))
        self.assertEqual((code, runner.pr_reads, len(runner.commands("merge"))), (0, 4, 1))  # 3 reads, then the review's 1 (the diff comes from git, #655)
        self.assertEqual(runner.sleep.call_count, 2)

    def test_constants_are_the_specified_numbers(self):
        self.assertEqual((up.UNKNOWN_RETRIES, up.UNKNOWN_WAIT), (3, 2.0))

    def test_an_issue_lock_or_slot_that_cannot_be_taken_skips_the_pr(self):  # AC8
        log = lambda _: None  # noqa: E731
        descriptor = lock.acquire(self.workdir, "o__r", 7, log)
        self.assertIsNotNone(descriptor)
        code, runner = self.update()
        os.close(descriptor)
        self.assertEqual((code, runner.pr_reads, runner.commands("merge"), runner.added_labels()), (0, 0, [], []))
        held = slots.acquire(self.workdir, 1, 99, log)  # the only slot is taken
        self.assertIsNotNone(held)
        code, runner = self.update()
        slots.release(held, 99, log)
        self.assertEqual((code, runner.pr_reads, runner.commands("merge"), runner.added_labels()), (0, 0, [], []))
        self.assertEqual(len(self.update()[1].commands("merge")), 1)  # free again: it runs

    def test_running_blocked_and_unlabeled_issues_are_not_candidates(self):
        for labels in ((mvi.APPROVED, mvi.IMPLEMENTED, mvi.RUNNING), (mvi.APPROVED, mvi.REVIEWED, mvi.BLOCKED),
                       (mvi.APPROVED,)):
            _, runner = self.update(labels=labels)
            self.assertEqual((runner.pr_reads, runner.commands("merge")), (0, []), labels)
        _, runner = self.update(labels=(mvi.APPROVED, mvi.REVIEWED))  # reviewed is a candidate
        self.assertEqual(len(runner.commands("merge")), 1)


class EntryTest(unittest.TestCase):
    def test_update_once_is_an_entry_with_repo_and_workdir(self):
        args = mvi.parse_args(["update-once", "--repo", "o/r", "--workdir", "/w"])
        self.assertEqual((args.command, args.repo, args.workdir), ("update-once", "o/r", "/w"))
        with mock.patch.object(mvi.Worker, "update_once", return_value=0) as called:
            self.assertEqual(mvi.main(["update-once", "--repo", "o/r", "--workdir", "/w"]), 0)
        called.assert_called_once_with("/w")

    def test_the_other_entries_still_dispatch(self):
        for command, method in (("review-once", "review_once"), ("cleanup-once", "cleanup_once")):
            with mock.patch.object(mvi.Worker, method, return_value=0) as called:
                self.assertEqual(mvi.main([command, "--repo", "o/r", "--workdir", "/w"]), 0)
            called.assert_called_once_with("/w")

    def test_conflict_files_reads_the_merge_tree_output(self):
        self.assertEqual(up.conflict_files("tree\na\nb c\n"), ["a", "b c"])
        self.assertEqual(up.conflict_files("tree\na\n\nAuto-merging a\n"), ["a"])
        self.assertEqual(up.conflict_files(""), [])


if __name__ == "__main__":
    unittest.main()


class CompareTest(UpdateCase):
    def test_clean_with_behind_by_updates_through_to_the_review(self):  # AC1
        code, runner = self.update(states=("clean",), behind_by=1)
        self.assertEqual(code, 0)
        self.assertEqual((len(runner.commands("merge")), len(runner.commands("push"))), (1, 1))
        self.assertIn("reviewed head: `0c2d22`", " ".join(runner.pr_comments()))
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.RUNNING, mvi.REVIEWED])
        compare = [a[6] for a, _, _ in runner.calls if a[:2] == ["gh", "api"] and "/compare/" in a[6]]
        self.assertEqual(compare[0], "repos/o/r/compare/main...0a1b11")  # base...the PR head sha

    def test_blocked_with_behind_by_still_updates(self):  # AC2
        for state in ("blocked", "unstable", "behind"):
            code, runner = self.update(states=(state,), behind_by=3)
            self.assertEqual((code, len(runner.commands("merge")), len(runner.commands("push"))), (0, 1, 1), state)

    def test_behind_by_zero_does_nothing_whatever_the_state_says(self):  # AC3
        for state in ("clean", "behind", "blocked"):
            code, runner = self.update(states=(state,), behind_by=0)
            self.assertEqual(code, 0, state)
            self.assertEqual((runner.commands("merge"), runner.commands("worktree"), runner.added_labels(),
                              runner.pr_comments(), runner.issue_comments()), ([], [], [], [], []), state)

    def test_dirty_is_a_conflict_whatever_behind_by_is(self):  # AC4
        for behind_by in (0, 2):
            code, runner = self.update(states=("dirty",), behind_by=behind_by, fail={"merge-tree": "T\na.py\n"})
            self.assertEqual(code, 1, behind_by)
            self.assertIn("blocked [HUMAN_DECISION]", runner.issue_comments()[0])
            self.assertIn(mvi.BLOCKED, runner.added_labels())
            self.assertEqual(runner.commands("merge"), [])

    def test_a_failed_or_malformed_compare_skips_the_cycle_without_blocking(self):  # AC5
        cases = [{"fail": {"/compare/": "HTTP 500"}}, {"compare": "not json"}, {"compare": {"status": "diverged"}},
                 {"compare": {"behind_by": "2"}}, {"compare": {"behind_by": -1}}, {"compare": ["x"]}]
        for kwargs in cases:
            code, runner = self.update(**kwargs)
            self.assertEqual((runner.commands("merge"), runner.commands("push"), runner.commands("worktree")),
                             ([], [], []), kwargs)
            self.assertEqual((runner.added_labels(), runner.pr_comments(), runner.issue_comments()), ([], [], []), kwargs)
            self.assertNotIn(mvi.BLOCKED, [l["name"] for l in runner.issue["labels"]])
            self.assertTrue([m for m in self.logs if "update check failed" in m], kwargs)  # the reason is logged
