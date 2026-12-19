"""Tests for Ready after a passing review and for `cleanup-once` (#432), with a fake gh/git runner."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_cleanup as cl  # noqa: E402
import kagari_mvi_exec as ex  # noqa: E402
import kagari_mvi_lock as lock  # noqa: E402
from kagari_mvi_testkit import REVIEW_BODY, FakeRunner, issue, stream  # noqa: E402

PASSING = "AC1: PASS — greet.py:1\nAC2: PASS — test_greet.py:3\nTESTS: PASS — test_greet checks AC1"
READY = {"data": {"markPullRequestReadyForReview": {"pullRequest": {"isDraft": False}}}}
REPORT = mvi.TEST_REPORT_PREFIX + "\n- tested commit: `%s`\n- test command: `t`\n- exit code: %d\n"


class ReadyTest(unittest.TestCase):
    def review(self, text=PASSING, report=REPORT % ("abc123", 0), ready=READY):
        implemented = issue(7, [mvi.APPROVED, mvi.IMPLEMENTED])
        implemented["body"] = REVIEW_BODY
        runner = FakeRunner({
            ("GET", "repos/o/r/issues?"): [implemented],
            ("GET", "repos/o/r/pulls?"): [{"number": 70}],
            ("DIFF", "repos/o/r/pulls/70"): "+def greet(): ...\n",
            ("GET", "repos/o/r/pulls/70"): {"number": 70, "node_id": "PR_n70", "head": {"sha": "abc123"}, "base": {"sha": "base123", "repo": {"default_branch": "main"}}},
            ("GET", "user"): {"login": "runner"},
            ("GET", "repos/o/r/issues/70/comments"): [{"user": {"login": "runner"}, "body": report}],
            ("POST", "graphql"): ready,
        })
        runner.outputs["stream-json"] = stream(text)
        with tempfile.TemporaryDirectory() as workdir:
            code = mvi.Worker("o/r", run=runner, log=lambda _: None).review_once(workdir)
        marks = [args for args, _, _ in runner.calls if "markPullRequestReadyForReview" in " ".join(args)]
        comments = [body["body"] for body in runner.api_calls("POST", "repos/o/r/issues/70/comments")]
        return code, marks, comments, runner

    def test_all_pass_with_a_passing_test_of_this_head_marks_ready(self):
        code, marks, comments, runner = self.review()
        self.assertEqual(code, 0)
        self.assertEqual(len(marks), 1)
        self.assertIn("id=PR_n70", marks[0])
        self.assertIn("ready for review: yes", comments[0])
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.REVIEWED])

    def test_anything_short_of_all_pass_stays_draft_and_says_why(self):
        for kwargs, reason in (
                ({"text": PASSING.replace("AC2: PASS", "AC2: FAIL")}, "not every criterion is PASS"),
                ({"text": PASSING.replace("AC2: PASS — test_greet.py:3\n", "")}, "not every criterion"),
                ({"text": PASSING.replace("TESTS: PASS", "TESTS: UNKNOWN")}, "TESTS is UNKNOWN"),
                ({"text": PASSING.rsplit("\n", 1)[0]}, "TESTS is UNKNOWN"),
                ({"report": REPORT % ("abc123", 1)}, "no passing runner test of this head"),
                ({"report": REPORT % ("old999", 0)}, "no passing runner test of this head"),
                # Test output and Claude's declaration are free text inside code blocks.
                ({"report": REPORT % ("abc123", 1) + "\n```\n- exit code: 0\n```\n"}, "no passing runner"),
                ({"report": mvi.TEST_REPORT_PREFIX + "\n\n```\n- tested commit: `abc123`\n- exit code: 0\n```\n"},
                 "no passing runner"),
                ({"report": (REPORT % ("old999", 0)) + "```\n- tested commit: `abc123`\n```\n"}, "no passing runner"),
                # A protected path may hold a newline; it must not forge the exit code line.
                ({"report": ex.report("t", 1, "out", {"status": "x", "denials": 0}, "abc123",
                                      [".claude/a\n- exit code: 0"])}, "no passing runner")):
            with self.subTest(reason=reason):
                code, marks, comments, runner = self.review(**kwargs)
                self.assertEqual((code, marks), (0, []))
                self.assertIn("the PR stays Draft (", comments[0])
                self.assertIn(reason, comments[0])
                self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.REVIEWED])

    def test_each_guard_of_the_exit_code_line_holds_alone(self):
        report = ex.report("t", 1, "out", {"status": "x", "denials": 0}, "abc123", [".claude/a\n- exit code: 0"])
        self.assertNotIn("\n- exit code: 0", report)  # the path stays on one line
        forged = mvi.TEST_REPORT_PREFIX + "\n- exit code: 0\n- test command: `t`\n- exit code: 1\n"
        self.assertEqual(mvi.runner_exit_code(forged), 1)  # only the line right under the command

    def test_a_reviewer_error_alone_keeps_draft(self):
        verdicts = [("PASS", "a"), ("PASS", "b")]
        ready, note = mvi.ready_decision({"verdicts": verdicts, "tests": ("PASS", "x"), "errored": True},
                                         True, REPORT % ("abc123", 0))
        self.assertFalse(ready)
        self.assertIn("ended with an error", note)

    def test_a_failed_ready_mutation_still_posts_the_verdicts_then_blocks(self):
        still_draft = {"data": {"markPullRequestReadyForReview": {"pullRequest": {"isDraft": True}}}}
        code, marks, comments, runner = self.review(ready=still_draft)
        self.assertEqual((code, len(marks)), (1, 1))
        self.assertIn("ready for review: failed", comments[0])
        self.assertIn("| AC1 |", comments[0])
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.BLOCKED])
        blocked = [body["body"] for body in runner.api_calls("POST", "repos/o/r/issues/7/comments")]
        self.assertIn("`ready`", blocked[0])


def merged(sha):
    return [{"number": 70, "state": "closed", "merged_at": "2026-11-18T00:00:00Z", "head": {"sha": sha}}]


class CleanupTest(unittest.TestCase):
    def cleanup(self, pulls, remote=("refs/heads/kagari/issue-7", "m7"), local="m7", dirs=None, fail=None, locked=()):
        routes = {("GET", "repos/o/r/pulls?state=all&head=o%%3Akagari%%2Fissue-%d&" % n): pulls.get(n, [])
                  for n in (7, 8, 9)}
        refs = [{"ref": remote[0], "object": {"sha": remote[1]}}] if remote else []
        routes[("GET", "repos/o/r/git/matching-refs/heads/kagari/issue-7")] = refs
        runner = FakeRunner(routes, fail=fail)
        runner.outputs = {"branch --list": "kagari/issue-7\nkagari/issue-8\n",
                          "refs/heads/kagari/issue-7": (local or "") + "\n"}
        workdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, workdir, True)
        wt = os.path.join(workdir, "wt", "o__r")
        os.makedirs(wt)
        for name in ("issue-7", "issue-7.verify", "issue-7.review", "issue-8", "issue-9.review", "notes")\
                if dirs is None else dirs:
            os.makedirs(os.path.join(wt, name))
        os.makedirs(os.path.join(workdir, "repos", "o__r", ".git"))
        for number in locked:  # another process holds these Issues (a real flock)
            self.addCleanup(os.close, lock.acquire(workdir, "o__r", number, lambda _: None))
        code = mvi.Worker("o/r", run=runner, log=lambda _: None).cleanup_once(workdir)
        joined = [" ".join(args) for args, _, _ in runner.calls]
        deleted = [args[6] for args, _, _ in runner.calls if args[:2] == ["gh", "api"] and args[3] == "DELETE"]
        return code, sorted(os.listdir(wt)), joined, deleted

    def test_only_merged_prs_lose_their_branches_and_directories(self):
        code, left, joined, deleted = self.cleanup({
            7: merged("m7"), 8: [{"number": 80, "state": "open"}], 9: [{"number": 90, "state": "closed"}]})
        self.assertEqual(code, 0)
        self.assertEqual(left, ["issue-8", "issue-9.review", "notes"])
        self.assertEqual([j for j in joined if "branch -D" in j][0].split()[-1], "kagari/issue-7")
        self.assertEqual(len([j for j in joined if "branch -D" in j]), 1)
        self.assertEqual(deleted, ["repos/o/r/git/refs/heads/kagari/issue-7"])

    def test_an_issue_locked_by_another_process_is_skipped(self):
        code, left, joined, deleted = self.cleanup({7: merged("m7")}, locked=(7,))
        self.assertEqual(code, 0)
        self.assertEqual(left, ["issue-7", "issue-7.review", "issue-7.verify", "issue-8", "issue-9.review", "notes"])
        self.assertEqual((deleted, [j for j in joined if "branch -D" in j]), ([], []))

    def test_kept_when_open_or_newer_than_the_merged_head(self):
        for kwargs in ({"pulls": {7: merged("m7") + [{"number": 71, "state": "open"}]}},
                       {"pulls": {7: merged("m7")}, "local": "new1", "fail": {"--is-ancestor": "no"}},
                       {"pulls": {7: merged("m7")}, "remote": ("refs/heads/kagari/issue-7", "new2")}):
            with self.subTest(kwargs=kwargs):
                code, left, joined, deleted = self.cleanup(**kwargs)
                self.assertEqual((code, deleted), (0, []))
                self.assertIn("issue-7", left)
                self.assertFalse(any("branch -D" in j for j in joined))

    def test_remote_branch_gone_or_only_a_prefix_match_is_not_deleted(self):
        for remote in (None, ("refs/heads/kagari/issue-70", "other")):
            code, left, joined, deleted = self.cleanup({7: merged("m7")}, remote=remote)
            self.assertEqual((code, deleted), (0, []))
            self.assertNotIn("issue-7", left)

    def test_a_branch_left_by_a_failed_run_is_retried_without_its_directories(self):
        code, left, joined, deleted = self.cleanup({7: merged("m7")}, dirs=())
        self.assertEqual(code, 0)
        self.assertTrue(any(j.endswith("branch -D kagari/issue-7") for j in joined))

    def test_a_local_branch_behind_the_merged_head_is_cleaned(self):
        code, left, joined, deleted = self.cleanup({7: merged("m7")}, local="old7", remote=None)
        self.assertEqual(code, 0)
        self.assertTrue(any("merge-base --is-ancestor old7 m7" in j for j in joined))
        self.assertNotIn("issue-7", left)
        code, left, joined, _ = self.cleanup({7: merged("m7")}, local="new7", remote=None,
                                             fail={"--is-ancestor new7": "not an ancestor"})
        self.assertEqual(code, 0)  # exit 1 from merge-base: not an ancestor, so kept
        self.assertIn("issue-7", left)

    def test_a_failing_ancestor_check_is_an_error_not_a_keep(self):
        def run(args, **_):
            if "--is-ancestor" in args:
                raise mvi.CommandError(args, 128, "fatal: bad object")
            return ""
        worker = mvi.Worker("o/r", run=run, log=lambda _: None)
        with self.assertRaises(mvi.CommandError):
            worker.is_ancestor("/c", "a", "b", 70)

    def test_one_failure_is_reported_and_the_rest_continue(self):
        for fail in ({"branch -D": "error: cannot delete"}, {"head=o%3Akagari%2Fissue-7": "HTTP 502"}):
            with self.subTest(fail=fail):
                code, left, joined, _ = self.cleanup({7: merged("m7"), 8: merged("m8")}, fail=fail)
                self.assertEqual(code, 0)  # a cleanup failure alone does not fail the service (#688)
                self.assertTrue(any("matching-refs/heads/kagari/issue-8" in j for j in joined))


class RealFind(FakeRunner):
    """Runs the agent's `find` for real, as the current user (no sudo, no -user), and records the order."""

    def __init__(self, routes, fail_delete=False):
        super().__init__(routes, outputs={})
        self.fail_delete, self.order = fail_delete, []

    def __call__(self, args, **kwargs):
        if list(args[6:7]) == ["find"]:
            self.order.append("delete" if "-delete" in args else "chmod")
            if "-delete" in args and self.fail_delete:
                FakeRunner.__call__(self, args, **kwargs)
                raise mvi.CommandError(args, 1, "find: cannot delete 'x': Directory not empty")
            subprocess.run([a for a in args[6:] if a not in ("-user", "kagari-agent")], check=True)
        return FakeRunner.__call__(self, args, **kwargs)


class LeftoverTest(unittest.TestCase):
    """#688: the agent user deletes what it owns before the runner's rmtree; failures are commented once."""

    def setUp(self):
        self.workdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.workdir, True)
        self.addCleanup(subprocess.run, ["chmod", "-R", "u+rwx", self.workdir])  # runs first
        self.wt = os.path.join(self.workdir, "wt", "o__r")
        os.makedirs(os.path.join(self.workdir, "repos", "o__r", ".git"))
        self.logs = []

    def private_tree(self, number):
        """What pytest leaves: a 0700 directory holding a file and another 0700 directory."""
        top = os.path.join(self.wt, "issue-%d" % number)
        cache = os.path.join(top, "components", "inbox-api", ".pytest_cache")
        os.makedirs(os.path.join(cache, "v", "cache"))
        for path in (os.path.join(cache, "README.md"), os.path.join(cache, "v", "cache", "lastfailed")):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("x")
        os.chmod(os.path.join(cache, "v", "cache"), 0o700)
        os.chmod(cache, 0o700)
        return top

    def routes(self, numbers=(7,), comments=()):
        routes = {}
        for n in numbers:
            routes[("GET", "repos/o/r/pulls?state=all&head=o%%3Akagari%%2Fissue-%d&" % n)] = merged("m%d" % n)
            routes[("GET", "repos/o/r/issues/%d/comments" % n)] = [{"body": body} for body in comments]
        return routes

    def worker(self, runner):
        return mvi.Worker("o/r", run=runner, log=self.logs.append)

    def test_the_agent_deletes_its_private_directories_before_the_runner_rmtree(self):  # AC1
        top = self.private_tree(7)
        runner = RealFind(self.routes())
        with mock.patch.object(ex.shutil, "rmtree", side_effect=AssertionError("nothing is left for rmtree")):
            self.assertEqual(self.worker(runner).cleanup_once(self.workdir), 0)
        self.assertFalse(os.path.lexists(top))  # the find the agent runs deleted the 0700 tree, depth first
        self.assertEqual(runner.order, ["chmod", "delete"])
        self.assertIn(["sudo", "-n", "-u", "kagari-agent", "-H", "--", "find", top, "-user", "kagari-agent",
                       "-depth", "-delete"], [args for args, _, _ in runner.calls])
        self.assertEqual(runner.api_calls("POST", "repos/o/r/issues/7/comments"), [])

    def test_the_agent_delete_comes_before_rmtree_when_something_is_left(self):  # AC1: the order, with rmtree called
        top = self.private_tree(7)
        runner, real = RealFind(self.routes()), subprocess.run

        def keep_top(argv, **kwargs):  # the top directory is the runner's: the agent's find must leave it
            return real(argv + ["-mindepth", "1"] if "-delete" in argv else argv, **kwargs)

        def rmtree(path):
            runner.order.append("rmtree %s %s" % (path, os.listdir(path)))

        with mock.patch.object(subprocess, "run", keep_top), mock.patch.object(ex.shutil, "rmtree", rmtree):
            self.worker(runner).cleanup_once(self.workdir)
        self.assertEqual(runner.order, ["chmod", "delete", "rmtree %s []" % top])

    def test_a_failed_agent_delete_still_tries_the_runner_rmtree(self):  # AC2
        top = self.private_tree(7)
        runner = RealFind(self.routes(), fail_delete=True)
        with mock.patch.object(ex.shutil, "rmtree", wraps=shutil.rmtree) as rmtree:
            self.assertEqual(self.worker(runner).cleanup_once(self.workdir), 0)
        rmtree.assert_called_once_with(top)
        self.assertEqual(runner.order, ["chmod", "delete"])
        self.assertFalse(os.path.lexists(top))
        self.assertTrue(any("agent could not delete" in line and "Directory not empty" in line for line in self.logs))
        self.assertTrue(any(line.startswith("#7 cleaned") for line in self.logs))

    def denied(self, numbers, comments=(), fail=None, only=7):
        """One cycle in which rmtree of issue-<only> fails as on caspar; returns (code, runner, the denied path)."""
        for n in numbers:
            os.makedirs(os.path.join(self.wt, "issue-%d" % n), exist_ok=True)
        path = os.path.join(self.wt, "issue-%d" % only, "components", "inbox-api", ".pytest_cache", "v", "cache")
        runner, real = FakeRunner(self.routes(numbers, comments), fail=fail, outputs={}), shutil.rmtree

        def rmtree(target):
            if target.endswith("issue-%d" % only):
                raise PermissionError(13, "Permission denied", path)
            real(target)

        with mock.patch.object(ex.shutil, "rmtree", rmtree):
            code = self.worker(runner).cleanup_once(self.workdir)
        return code, runner, path

    def test_a_failed_issue_does_not_stop_the_next_issue(self):  # AC3
        code, runner, _ = self.denied((7, 8))
        self.assertEqual(sorted(os.listdir(self.wt)), ["issue-7"])  # 7 failed and stays; 8 was cleaned after it
        self.assertTrue(any(line.startswith("#7 cleanup failed") for line in self.logs))
        self.assertTrue(any(line.startswith("#8 cleaned") for line in self.logs))
        self.assertEqual(runner.api_calls("POST", "repos/o/r/issues/8/comments"), [])

    def test_the_reason_is_commented_once_and_not_again_in_the_next_cycle(self):  # AC4
        _, runner, path = self.denied((7,))
        posted = [body["body"] for body in runner.api_calls("POST", "repos/o/r/issues/7/comments")]
        self.assertEqual(len(posted), 1)
        self.assertIn(cl.FAILED_MARK, posted[0])
        self.assertIn("[Errno 13] Permission denied: '%s'" % path, posted[0])
        code, runner, _ = self.denied((7,), comments=["unrelated", posted[0]])  # next cycle: GitHub has the comment
        self.assertEqual(runner.api_calls("POST", "repos/o/r/issues/7/comments"), [])
        self.assertEqual(len([line for line in self.logs if line.startswith("#7 cleanup failed")]), 2)
        self.assertTrue(os.path.isdir(os.path.join(self.wt, "issue-7")))  # tried again, failed again

    def test_a_comment_that_cannot_be_posted_does_not_stop_the_rest(self):  # AC4 (requirement 4, last sentence)
        code, runner, _ = self.denied((7, 8), fail={"issues/7/comments": "HTTP 502"})
        self.assertEqual(code, 0)
        self.assertEqual(sorted(os.listdir(self.wt)), ["issue-7"])
        self.assertTrue(any("could not post the cleanup-failed comment" in line for line in self.logs))

    def test_cleanup_failures_alone_exit_zero_and_other_failures_do_not(self):  # AC5
        code, _, path = self.denied((7,))
        self.assertEqual(code, 0)
        self.assertIn("#7 cleanup failed: [Errno 13] Permission denied: '%s'" % path, self.logs)
        self.logs.clear()
        runner = FakeRunner(self.routes(), fail={"branch --list": "fatal: not a git repository"})
        self.assertEqual(self.worker(runner).cleanup_once(self.workdir), 1)  # the list of Issues: still a failure
        self.assertTrue(self.logs[0].startswith("cleanup failed before any Issue"))


if __name__ == "__main__":
    unittest.main()
