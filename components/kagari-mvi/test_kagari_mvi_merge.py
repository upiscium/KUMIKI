"""Tests for `merge-once` (#697, ADR-0016 b-2): which PRs are judged, the judge without tools, the clause
check, the merge with its record, and the one "a human must decide" comment per head."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_merge as merge  # noqa: E402
from kagari_mvi_report import review_report  # noqa: E402
from kagari_mvi_state import ready_decision  # noqa: E402
from kagari_mvi_testkit import REVIEW_BODY, issue, stream, FakeRunner  # noqa: E402

HEAD, VERSION, MERGE_COMMIT = "abc123", "0123456789abcdef0123", "fedcba9876543210"
ORACLE = {".kumiki/oracle/oracle.md": "# Oracle\n- merge.md\n- never.md\n- asking.md\n",
          ".kumiki/oracle/merge.md": "- **M1** A change of documents only may be merged without a human.\n",
          ".kumiki/oracle/never.md": "- **N1** Never delete the audit log.\n",
          ".kumiki/oracle/asking.md": "- **A1** Ask a human for a change of the public API.\n"}
TEST_REPORT = mvi.TEST_REPORT_PREFIX + ".\n\n- tested commit: `%s`\n- test command: `t` (run)\n- exit code: 0\n" % HEAD
READ_ONLY = ("no-review", "stale", "fail", "unknown", "tests", "out", "errored", "test-stale", "test-failed",
             "pending", "queued-status", "failed", "failed-status", "draft", "blocked", "human-pr", "fork")

ADR_0016 = "0016-oracle-driven-decisions.md"
D4_NUMBERS = tuple("%d." % n for n in range(1, 9))
D4_WORDS = (("conflicts with the oracle",), ("does not let you decide", "no clause can be quoted"), ("did not foresee",),
            ("contradict each other", "no longer matches reality"), ("Permissions or secrets", "protected files"),
            ("grounds are missing", "several projects"), ("a human overturned",), ("oracle itself is changed",))


def review(head=HEAD, verdicts=("PASS", "PASS"), tests="PASS", delegation=None, errored=False):
    """The review comment as review-once writes it (the real functions), for these verdicts."""
    outcome = {"verdicts": [(v, "why | not") for v in verdicts], "tests": (tests, "t"), "denials": 0,
               "delegation": (delegation, "d") if delegation else None, "errored": errored, "reviewer": "claude"}
    return review_report(head, ["one", "two"], outcome, True) + ready_decision(outcome, True, TEST_REPORT)[1]


def answer(decision="merge", clause=".kumiki/oracle/merge.md #M1", **more):
    return stream("thinking aloud\n" + json.dumps(dict({"decision": decision, "clause": clause, "reason": "docs only"}, **more)))


class Runner(FakeRunner):
    """After `gh pr merge`, the PR reads as merged."""

    def __call__(self, args, cwd=None, input=None, timeout=None):
        out = super().__call__(args, cwd=cwd, input=input, timeout=timeout)
        if list(args[:3]) == ["gh", "pr", "merge"]:
            key = ("GET", "repos/o/r/pulls/90")
            self.routes[key] = dict(self.routes[key], state="closed", merged=True, merge_commit_sha=MERGE_COMMIT)
        return out


class MergeBase(unittest.TestCase):
    def runner(self, judge=None, comments=None, oracle=ORACLE, files=None, runs=None, statuses=None,
               pr=None, labels=(mvi.APPROVED, mvi.REVIEWED)):
        reviewed = issue(7, list(labels))
        reviewed["body"] = REVIEW_BODY
        pull = {"number": 90, "state": "open", "draft": False, "user": {"login": "runner"}, "changed_files": 1,
                "head": {"sha": HEAD, "ref": "kagari/issue-7", "repo": {"full_name": "o/r"}},
                "base": {"sha": "base1", "ref": "main", "repo": {"default_branch": "main"}}}
        pull.update(pr or {})
        if comments is None:
            comments = [TEST_REPORT, review()]
        files = files if files is not None else [{"filename": "docs/a.md", "status": "modified", "additions": 2, "deletions": 1}]
        pull["changed_files"] = len(files)
        runs = runs if runs is not None else [{"status": "completed", "conclusion": "success"}]
        statuses = statuses or []
        routes = {
            ("GET", "repos/o/r/pulls?"): [pull],
            ("GET", "repos/o/r/pulls/90/files"): files,
            ("GET", "repos/o/r/pulls/90"): pull,
            ("GET", "user"): {"login": "runner"},
            ("GET", "repos/o/r/issues/90/comments"): [
                c if isinstance(c, dict) else {"user": {"login": "runner"}, "body": c} for c in comments],
            ("GET", "repos/o/r/issues/7"): reviewed,
            ("GET", "repos/o/r/commits/%s/check-runs" % HEAD): {"total_count": len(runs), "check_runs": runs},
            ("GET", "repos/o/r/commits/%s/status" % HEAD): {"total_count": len(statuses), "statuses": statuses},
            ("GET", "repos/o/r"): {"default_branch": "main"},
            ("DIFF", "x"): "diff --git a/docs/a.md b/docs/a.md\n+THE DIFF BODY\n"}
        outputs = {"stream-json": judge if judge is not None else answer(), "rev-parse --verify": "tip1\n",
                   "ls-tree": "\0".join(oracle), "log -1": VERSION + "\n"}
        outputs.update({"show tip1:" + path: text for path, text in oracle.items()})
        return Runner(routes, outputs=outputs)

    def once(self, runner):
        with tempfile.TemporaryDirectory() as workdir:
            os.makedirs(os.path.join(workdir, "repos", "o__r"))
            self.logs = []
            worker = mvi.Worker("o/r", run=runner, log=self.logs.append)
            worker.slots_path = os.path.join(workdir, "no-slots-file")
            return worker.merge_once(workdir)

    def judged(self, runner):
        return [args for args, _, _ in runner.calls if "stream-json" in args]

    def merges(self, runner):
        return [args for args, _, _ in runner.calls if args[:3] == ["gh", "pr", "merge"]]

    def posted(self, runner):
        return [body["body"] for body in runner.api_calls("POST", "repos/o/r/issues/90/comments")]

    def writes(self, runner):
        return [args for args, _, _ in runner.calls if args[:2] == ["gh", "api"] and args[3] != "GET"]


class NotJudgedTest(MergeBase):
    def cases(self):
        return {
            "no-review": dict(comments=[TEST_REPORT]),
            "stale": dict(comments=[TEST_REPORT, review(head="0ld999")]),
            "fail": dict(comments=[TEST_REPORT, review(verdicts=("PASS", "FAIL"))]),
            "unknown": dict(comments=[TEST_REPORT, review(verdicts=("UNKNOWN", "PASS"))]),
            "tests": dict(comments=[TEST_REPORT, review(tests="FAIL")]),
            "out": dict(comments=[TEST_REPORT, review(delegation="OUT")]),
            "errored": dict(comments=[TEST_REPORT, review(errored=True)]),
            "test-stale": dict(comments=[TEST_REPORT.replace(HEAD, "0ld999"), review()]),
            "test-failed": dict(comments=[TEST_REPORT.replace("exit code: 0", "exit code: 1"), review()]),
            "pending": dict(runs=[{"status": "completed", "conclusion": "success"}, {"status": "in_progress", "conclusion": None}]),
            "queued-status": dict(statuses=[{"state": "pending"}]),
            "failed": dict(runs=[{"status": "completed", "conclusion": "failure"}]),
            "failed-status": dict(statuses=[{"state": "success"}, {"state": "error"}]),
            "draft": dict(pr={"draft": True}),
            "blocked": dict(labels=(mvi.APPROVED, mvi.REVIEWED, mvi.BLOCKED)),
            "human-pr": dict(pr={"user": {"login": "alice"}}),
            "fork": dict(pr={"head": {"sha": HEAD, "ref": "kagari/issue-7", "repo": {"full_name": "eve/r"}}}),
            "protected": dict(files=[{"filename": "docs/a.md"}, {"filename": ".github/workflows/ci.yml"}]),
            "protected-oracle": dict(files=[{"filename": ".kumiki/oracle/merge.md"}]),
            "protected-renamed-from": dict(files=[{"filename": "notes.md", "previous_filename": "sub/CLAUDE.md"}]),
        }

    def test_the_complete_pr_is_judged_so_each_case_below_differs_by_one_condition(self):  # AC1 (the control)
        runner = self.runner()
        self.assertEqual(self.once(runner), 0)
        self.assertEqual((len(self.judged(runner)), len(self.merges(runner))), (1, 1))

    def test_a_pr_lacking_any_one_condition_is_not_judged_and_not_merged(self):  # AC1
        self.assertEqual(sorted(k for k in self.cases() if not k.startswith("protected")), sorted(READ_ONLY))
        for name, case in self.cases().items():
            with self.subTest(case=name):
                runner = self.runner(**case)
                self.assertEqual(self.once(runner), 0)
                self.assertEqual(self.judged(runner), [])
                self.assertEqual(self.merges(runner), [])
                if name in READ_ONLY:
                    self.assertEqual(self.writes(runner), [])  # nothing is written either

    def test_a_delegation_that_is_in_and_neutral_or_skipped_checks_are_judged(self):  # AC1 (the other side)
        runner = self.runner(comments=[TEST_REPORT, review(delegation="IN")], statuses=[{"state": "success"}],
                             runs=[{"status": "completed", "conclusion": c} for c in ("success", "neutral", "skipped")])
        self.assertEqual(self.once(runner), 0)
        self.assertEqual(len(self.merges(runner)), 1)

    def test_only_the_latest_review_counts(self):  # AC1
        runner = self.runner(comments=[TEST_REPORT, review(), review(verdicts=("FAIL", "PASS"))])
        self.once(runner)
        self.assertEqual(self.judged(runner), [])
        runner = self.runner(comments=[TEST_REPORT, review(verdicts=("FAIL", "PASS")), review(),
                                       {"user": {"login": "eve"}, "body": review(verdicts=("FAIL", "FAIL"))}])
        self.once(runner)  # a comment by someone else is not a review result
        self.assertEqual(len(self.merges(runner)), 1)

    def test_a_protected_file_asks_a_human_with_state_5_and_without_the_judge(self):  # AC1, requirement 1
        runner = self.runner(files=[{"filename": ".claude/settings.json"}])
        self.once(runner)
        (body,) = self.posted(runner)
        self.assertTrue(body.startswith(merge.ASK_PREFIX))
        self.assertIn("状態（ADR-0016 D4 の番号）: 5", body)
        self.assertIn(".claude/settings.json", body)
        again = self.runner(files=[{"filename": ".claude/settings.json"}], comments=[TEST_REPORT, review(), body])
        self.once(again)
        self.assertEqual(self.posted(again), [])

    def test_a_head_without_any_ci_asks_a_human_with_state_6_once_and_without_the_judge(self):  # #700 AC1
        runner = self.runner(runs=[], statuses=[])
        self.assertEqual(self.once(runner), 0)
        self.assertEqual((self.judged(runner), self.merges(runner)), ([], []))
        (body,) = self.posted(runner)
        self.assertEqual(len(self.writes(runner)), 1)  # the one comment only
        self.assertTrue(body.startswith(merge.ASK_PREFIX))
        self.assertIn("- head: `%s`" % HEAD, body)
        self.assertIn("状態（ADR-0016 D4 の番号）: 6", body)
        self.assertIn("CI が 1 つも無いので、D5 の CI の条件を確かめられない", body)
        self.assertIn("runner（判断役は呼んでいない）", body)
        again = self.runner(runs=[], statuses=[], comments=[TEST_REPORT, review(), body])  # the same head again
        self.assertEqual(self.once(again), 0)
        self.assertEqual((self.judged(again), self.merges(again), self.writes(again)), ([], [], []))
        old = merge.ask_body("0ld999", merge.NO_BASIS_STATE, merge.NO_CI, by_judge=False)  # asked for another head
        moved = self.runner(runs=[], statuses=[], comments=[TEST_REPORT, review(), old])
        self.once(moved)
        self.assertEqual((self.judged(moved), len(self.posted(moved))), ([], 1))

    def test_one_successful_check_run_or_status_is_enough_to_be_judged_as_before(self):  # #700 AC2
        for name, case in (("run", dict(runs=[{"status": "completed", "conclusion": "success"}], statuses=[])),
                           ("status", dict(runs=[], statuses=[{"state": "success"}]))):
            with self.subTest(case=name):
                runner = self.runner(**case)
                self.assertEqual(self.once(runner), 0)
                self.assertEqual((len(self.judged(runner)), len(self.merges(runner))), (1, 1))
                self.assertFalse(any(body.startswith(merge.ASK_PREFIX) for body in self.posted(runner)))

    def test_pending_and_failed_checks_are_still_skipped_without_a_comment(self):  # #700 AC3
        cases = {"pending": dict(runs=[{"status": "in_progress", "conclusion": None}]),
                 "pending-status": dict(runs=[], statuses=[{"state": "pending"}]),
                 "pending-unseen": dict(runs=[], statuses=[]),  # more statuses than were listed: pending, not none
                 "failure": dict(runs=[{"status": "completed", "conclusion": "failure"}]),
                 "failure-status": dict(runs=[], statuses=[{"state": "failure"}])}
        for name, case in cases.items():
            with self.subTest(case=name):
                runner = self.runner(**case)
                if name == "pending-unseen":
                    runner.routes[("GET", "repos/o/r/commits/%s/status" % HEAD)] = {"total_count": 101, "statuses": []}
                self.assertEqual(self.once(runner), 0)
                self.assertEqual((self.judged(runner), self.merges(runner), self.writes(runner)), ([], [], []))
                self.assertTrue(any("not judged: check runs or statuses of head %s: %s" % (HEAD, name.split("-")[0])
                                    in line for line in self.logs), self.logs)

    def test_the_review_text_the_merge_reads_is_the_text_review_once_writes(self):
        self.assertTrue(review().startswith(merge.REVIEW_PREFIX))
        self.assertIsNone(merge.review_problem(review(), HEAD, 2))
        self.assertIn("\n" + merge.READY_LINE, review())
        self.assertIsNotNone(merge.review_problem(review(), HEAD, 3))  # the Issue has another number of criteria
        fake = review(verdicts=("FAIL", "PASS")).replace("why \\| not", "x \\| AC1 \\| y \\| **PASS** \\| z", 1)
        self.assertEqual(merge.review_problem(fake, HEAD, 2), "not every criterion is PASS")


class NoOracleTest(MergeBase):
    def test_without_an_oracle_no_judge_runs_and_nothing_is_written(self):  # AC2
        runner = self.runner(oracle={})
        self.assertEqual(self.once(runner), 0)
        self.assertEqual((self.judged(runner), self.merges(runner), self.writes(runner)), ([], [], []))
        self.assertTrue(any("no oracle" in line for line in self.logs))
        with_one = self.runner()  # the same PR, with an oracle: judged
        self.once(with_one)
        self.assertEqual(len(self.judged(with_one)), 1)

    def test_an_oracle_directory_without_its_index_is_no_oracle(self):  # AC2
        runner = self.runner(oracle={k: v for k, v in ORACLE.items() if not k.endswith("oracle.md")})
        self.assertEqual(self.once(runner), 0)
        self.assertEqual((self.judged(runner), self.merges(runner), self.writes(runner)), ([], [], []))


class MergeTest(MergeBase):
    def test_merge_names_the_head_and_writes_one_record(self):  # AC3
        runner = self.runner()
        self.assertEqual(self.once(runner), 0)
        self.assertEqual(self.merges(runner), [["gh", "pr", "merge", "90", "--repo", "o/r", "--merge",
                                                "--match-head-commit", HEAD]])
        self.assertEqual(self.posted(runner), [
            "kagari-mvi: merged by oracle — .kumiki/oracle/merge.md #M1（oracle 01234567）。戻すには revert %s。" % MERGE_COMMIT])
        self.assertEqual(len(self.writes(runner)), 1)  # the record only: no label, no other comment

    def test_the_judge_gets_the_oracle_the_issue_the_diff_summary_and_the_review(self):  # requirement 2
        runner = self.runner()
        self.once(runner)
        (prompt,) = [given for args, _, given in runner.calls if "stream-json" in args]
        for text in list(ORACLE.values()) + ["--- file: .kumiki/oracle/never.md ---", "--- file: .kumiki/oracle/asking.md ---",
                                             "greet() returns Hello", "modified docs/a.md (+2 -1)", "THE DIFF BODY",
                                             "kagari-mvi: independent review", "reviewed head: `%s`" % HEAD]:
            self.assertIn(text.strip(), prompt)

    def test_a_failed_merge_writes_no_record_and_is_reported(self):  # AC3
        runner = self.runner()
        runner.fail = {"gh pr merge": "Head branch was modified"}
        self.assertEqual(self.once(runner), 1)
        self.assertEqual(self.posted(runner), [])
        self.assertTrue(any("PR #90 failed" in line and "Head branch was modified" in line for line in self.logs))


class ClauseTest(MergeBase):
    def test_a_clause_the_oracle_lacks_or_of_never_or_asking_is_not_merged_but_asked(self):  # AC4
        for clause in (".kumiki/oracle/merge.md #M9", ".kumiki/oracle/absent.md #M1", ".kumiki/oracle/never.md #N1",
                       ".kumiki/oracle/asking.md #A1", "merge.md #M1", ".kumiki/oracle/merge.md", "", None, 7,
                       ".kumiki/oracle/merge.md #*", ".kumiki/oracle/../oracle/merge.md #M1"):
            with self.subTest(clause=clause):
                runner = self.runner(judge=answer(clause=clause))
                self.assertEqual(self.once(runner), 0)
                self.assertEqual(self.merges(runner), [])
                (body,) = self.posted(runner)
                self.assertTrue(body.startswith(merge.ASK_PREFIX))
                self.assertIn("根拠の条項を確かめられない", body)

    def test_the_clause_is_checked_against_the_files_that_were_read(self):  # AC4
        files = {"files": list(ORACLE.items())}
        self.assertEqual(merge.verified_clause(files, " .kumiki/oracle/merge.md  #M1 "), ".kumiki/oracle/merge.md #M1")
        self.assertIsNone(merge.verified_clause(files, ".kumiki/oracle/merge.md #M"))  # `**M**` is not in the file
        self.assertIsNone(merge.verified_clause({"files": [(".kumiki/oracle/sub/never.md", "**N1**")]},
                                                ".kumiki/oracle/sub/never.md #N1"))
        plain = {"files": [(".kumiki/oracle/merge.md", "M1 is mentioned but is not a clause\n")]}
        self.assertIsNone(merge.verified_clause(plain, ".kumiki/oracle/merge.md #M1"))

    def test_an_answer_that_is_not_the_json_line_is_asked_not_merged(self):  # AC4
        for text in (stream("merge it"), stream('{"decision": "approve"}'), stream('{"decision": "merge", '),
                     stream(json.dumps({"decision": "merge", "clause": ".kumiki/oracle/merge.md #M1"}), is_error=True)):
            runner = self.runner(judge=text)
            self.once(runner)
            self.assertEqual(self.merges(runner), [])
            self.assertEqual(len(self.posted(runner)), 1)


class AskTest(MergeBase):
    def test_ask_writes_the_state_and_reason_once_per_head(self):  # AC5
        judge = answer("ask", ".kumiki/oracle/asking.md #A1", state=3, reason="the public API changes\n@alice `x`")
        runner = self.runner(judge=judge)
        self.assertEqual(self.once(runner), 0)
        self.assertEqual(self.merges(runner), [])
        (body,) = self.posted(runner)
        self.assertTrue(body.startswith(merge.ASK_PREFIX))
        self.assertIn("- head: `%s`" % HEAD, body)
        self.assertIn("状態（ADR-0016 D4 の番号）: 3", body)
        self.assertIn("- 理由: `the public API changes @alice 'x'`", body)  # one code span: no mention, no markup
        self.assertIn("- 引用した条項: `.kumiki/oracle/asking.md #A1`", body)
        again = self.runner(judge=judge, comments=[TEST_REPORT, review(), body])  # the same head, a second run
        self.assertEqual(self.once(again), 0)
        self.assertEqual((self.judged(again), self.merges(again), self.posted(again)), ([], [], []))

    def test_an_ask_of_an_older_head_or_by_someone_else_does_not_count(self):  # AC5
        judge = answer("ask", "", state=2, reason="r")
        old = merge.ask_body("0ld999", 2, "r")
        theirs = {"user": {"login": "eve"}, "body": merge.ask_body(HEAD, 2, "r")}
        runner = self.runner(judge=judge, comments=[TEST_REPORT, review(), old, theirs])
        self.once(runner)
        self.assertEqual(len(self.judged(runner)), 1)
        (body,) = self.posted(runner)
        self.assertIn("- 引用した条項: 無し", body)

    def asked(self, clause, **more):
        runner = self.runner(judge=answer("ask", clause, **more))
        self.assertEqual(self.once(runner), 0)
        self.assertEqual(self.merges(runner), [])
        (body,) = self.posted(runner)
        return next(line for line in body.splitlines() if line.startswith("- 状態（ADR-0016 D4 の番号）: "))

    def test_the_rules_list_the_eight_states_of_d4_and_never_is_state_1(self):  # #702 AC1
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "docs", "adr",
                               ADR_0016), encoding="utf-8") as handle:
            section = handle.read().split("\n### D4 ", 1)[1].split("\n### ", 1)[0]
        self.assertEqual(len([line for line in section.splitlines() if line[:2] in D4_NUMBERS]), 8)  # the ADR has 8
        lines = [line.strip() for line in merge.JUDGE_RULES.splitlines()]
        for number, words in enumerate(D4_WORDS, 1):
            (line,) = [line for line in lines if line.startswith("%d. " % number)]
            for word in words:
                self.assertIn(word, line)
        self.assertEqual([line for line in lines if line.startswith(("0. ", "9. "))], [])
        rules = " ".join(merge.JUDGE_RULES.split())
        self.assertIn("1 to 8", rules)
        self.assertIn("ADR-0016 D4", rules)
        self.assertIn("A PR that meets a clause of `never.md` is state 1.", rules)
        self.assertNotIn("use the oracle's own numbering", rules)

    def test_a_never_clause_without_a_valid_state_is_recorded_as_state_1(self):  # #702 AC2
        for more in ({}, {"state": None}, {"state": 0}, {"state": "none"}, {"state": True}, {"state": 100}, {"state": [1]}):
            with self.subTest(more=more):
                self.assertEqual(self.asked(".kumiki/oracle/never.md #N1", **more), "- 状態（ADR-0016 D4 の番号）: 1")

    def test_without_a_state_and_without_a_never_clause_the_state_stays_none(self):  # #702 AC3
        for clause in (".kumiki/oracle/asking.md #A1", ".kumiki/oracle/merge.md #M1", "", None, 7, "never.md #N1",
                       ".kumiki/oracle/never.md", ".kumiki/oracle/never.md #N9", ".kumiki/oracle/sub/never.md #N1"):
            for more in ({}, {"state": 0}, {"state": "x"}):
                with self.subTest(clause=clause, more=more):
                    self.assertEqual(self.asked(clause, **more),
                                     "- 状態（ADR-0016 D4 の番号）: 無し（どの番号にも当てはまらない、または不明）")

    def test_a_valid_state_of_the_judge_is_recorded_as_it_is(self):  # #702 AC4
        for clause in (".kumiki/oracle/never.md #N1", ".kumiki/oracle/asking.md #A1", ""):
            for state in (1, 2, 4, 8, "3", 12):
                with self.subTest(clause=clause, state=state):
                    self.assertEqual(self.asked(clause, state=state), "- 状態（ADR-0016 D4 の番号）: %s" % state)


class JudgeToolsTest(MergeBase):
    def test_the_judge_is_started_without_any_tool(self):  # AC6
        runner = self.runner()
        self.once(runner)
        (argv,) = self.judged(runner)
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv.count("--tools"), 1)
        settings = json.loads(next(a for a in argv if a.startswith("--settings=")).split("=", 1)[1])
        self.assertEqual(settings["permissions"]["allow"], [])
        for tool in ("Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch"):
            self.assertIn(tool, settings["permissions"]["deny"])
            self.assertNotIn(tool, [a for a in argv if not a.startswith("--settings=") and a != argv[argv.index("--append-system-prompt") + 1]])
        for flag in ("--allowedTools", "--allowed-tools", "--add-dir", "--dangerously-skip-permissions"):
            self.assertNotIn(flag, argv)
        self.assertIn("--restricted", argv)
        self.assertEqual(argv[:6], ["sudo", "-n", "-u", "kagari-agent", "-H", "--"])  # as the agent user, not the runner


class CliAndReadmeTest(unittest.TestCase):
    def test_the_cli_has_merge_once(self):
        args = mvi.parse_args(["merge-once", "--repo", "o/r", "--workdir", "/w"])
        self.assertEqual((args.command, args.repo, args.workdir), ("merge-once", "o/r", "/w"))
        self.assertTrue(callable(mvi.Worker("o/r").merge_once))

    def test_the_readme_describes_merge_once(self):  # AC8
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "README.md"), encoding="utf-8") as handle:
            text = handle.read()
        section = text.split("\n## `merge-once` の動作", 1)[1].split("\n## ", 1)[0]
        for word in ("kagari/issue-", "check runs", "保護ファイル", "tools 無し", '{"decision": "merge" | "ask"',
                     "`never.md`・`asking.md`", "--match-head-commit", "kagari-mvi: merged by oracle — ",
                     "head ごとに 1 回", "check run も status も 1 つも無い head", "状態は ADR-0016 D4 の 6",
                     "状態の番号の決め方", "ADR-0016 D4 の 1〜8", "`.kumiki/oracle/never.md` にある条項なら runner が 1",  # #702 AC5
                     "CI が 1 つも無いので、D5 の CI の条件を確かめられない", "oracle の無いリポジトリでは、何もしません", "`update-once` の後、`orientation-once` の前"):
            self.assertIn(word, section)


if __name__ == "__main__":
    unittest.main()
