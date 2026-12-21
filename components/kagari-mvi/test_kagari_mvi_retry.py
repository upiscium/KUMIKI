"""Tests for closing a failed runner Draft PR when the Issue is approved again (#707)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
from kagari_mvi_classify import STEPS, classify  # noqa: E402
from kagari_mvi_exec import Blocked  # noqa: E402
from kagari_mvi_limit import LIMIT_EXIT_CODE  # noqa: E402
from kagari_mvi_testkit import FakeRunner, edited, issue, labeled  # noqa: E402
from test_kagari_mvi_limit import limit_stream  # noqa: E402

SHA = "a" * 40
TITLE = "kagari-mvi: implement #7"


def failed_pr(**change):
    pr = {"number": 70, "html_url": "u", "draft": True, "created_at": "2026-11-13T00:00:00Z",
          "user": {"login": "kagari-runner"}, "head": {"sha": SHA, "repo": {"full_name": "o/r"}}}
    pr.update(change)
    return pr


def commit(title=TITLE, sha=SHA):
    return {"sha": sha, "commit": {"message": title + "\n\nbody"}}


class RetryTest(unittest.TestCase):
    def routes(self, pr, commits=None, open_after=False):
        return {
            ("GET", "user"): {"login": "kagari-runner"},
            ("GET", "repos/o/r/pulls/70/commits"): [commit()] if commits is None else commits,
            ("PATCH", "repos/o/r/pulls/70"): {"number": 70},
            ("GET", "repos/o/r/issues?"): [issue(7, [mvi.APPROVED])],
            ("GET", "repos/o/r/issues/7/timeline"): [labeled("upiscium")],
            ("GET", "repos/o/r/issues/7"): issue(7, [mvi.APPROVED]),
            ("GET", "repos/o/r/pulls?"): [pr] if pr else [],
            ("GET", "repos/o/r/labels"): [],
            ("GET", "repos/o/r/issues/7/comments"): [],
            ("POST", "repos/o/r/pulls"): {"number": 71, "html_url": "https://x/pull/71"},
            ("GET", "repos/o/r"): {"default_branch": "main"},
            ("POST", "graphql"): edited(None),
        }

    def run_once(self, runner):
        with tempfile.TemporaryDirectory() as workdir:
            return mvi.Worker("o/r", run=runner, log=lambda _: None).run_once(["upiscium"], workdir)

    def order(self, runner):
        names = []
        for args, _, body in runner.calls:
            if args[:2] != ["gh", "api"]:
                if "stream-json" in " ".join(args):
                    names.append("agent")
            elif args[6] == "repos/o/r/issues/70/comments":
                names.append("comment")
            elif args[3] == "PATCH":
                names.append("close")
            elif args[3] == "POST" and args[6] == "repos/o/r/pulls":
                names.append("new-pr")
        return names

    def test_failed_draft_pr_is_commented_closed_then_redone(self):  # AC1
        runner = FakeRunner(self.routes(failed_pr()))
        self.assertEqual(self.run_once(runner), 0)
        self.assertEqual(self.order(runner), ["comment", "close", "agent", "new-pr"])
        text = runner.api_calls("POST", "repos/o/r/issues/70/comments")[0]["body"]
        self.assertIn(SHA, text)
        self.assertIn("reopen", text)
        self.assertEqual(runner.api_calls("PATCH", "repos/o/r/pulls/70"), [{"state": "closed"}])
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.IMPLEMENTED])

    def assert_kept(self, pr, reason, commits=None):
        runner = FakeRunner(self.routes(pr, commits))
        self.assertEqual(self.run_once(runner), 1)
        self.assertEqual(self.order(runner), [])
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.BLOCKED])
        self.assertFalse(any(args[0] in ("git", "sudo") for args, _, _ in runner.calls))
        text = runner.api_calls("POST", "repos/o/r/issues/7/comments")[0]["body"]
        self.assertIn("PR #70", text)
        self.assertIn(reason, text)

    def test_a_pr_that_does_not_qualify_is_kept_and_the_reason_is_named(self):  # AC2
        cases = [
            (failed_pr(draft=False), "not a Draft", None),
            (failed_pr(head={"sha": SHA, "repo": {"full_name": "x/r"}}), "head is not in o/r", None),
            (failed_pr(user={"login": "human"}), "author is not the runner", None),
            (failed_pr(created_at="2026-11-15T00:00:00Z"), "not later than the PR creation", None),
            (failed_pr(), "2 commits", [commit(), commit("human fix", "b" * 40)]),
            (failed_pr(), "title is not", [commit("fix things")]),
            (failed_pr(), "not the PR head", [commit(sha="c" * 40)]),
        ]
        for pr, reason, commits in cases:
            with self.subTest(reason=reason):
                self.assert_kept(pr, reason, commits)

    def test_comment_or_close_failure_blocks_without_the_agent(self):  # AC3
        for key, closed in (("issues/70/comments", False), ("--method PATCH", True)):
            with self.subTest(key=key):
                runner = FakeRunner(self.routes(failed_pr()), fail={key: "HTTP 500"})
                self.assertEqual(self.run_once(runner), 1)
                self.assertEqual(self.order(runner), ["comment", "close"] if closed else ["comment"])
                self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.BLOCKED])
                self.assertIn("could not be closed", runner.api_calls("POST", "repos/o/r/issues/7/comments")[0]["body"])

    def test_usage_limit_after_close_is_continued_by_the_next_run(self):  # AC4
        runner = FakeRunner(self.routes(failed_pr()))
        runner.outputs["stream-json"] = limit_stream()
        self.assertEqual(self.run_once(runner), LIMIT_EXIT_CODE)
        self.assertEqual(self.order(runner), ["comment", "close", "agent"])
        self.assertEqual(runner.added_labels(), [mvi.RUNNING])
        self.assertEqual(runner.removed_labels(), ["kagari%3Arunning"])
        again = FakeRunner(self.routes(None))  # the closed PR is no longer open
        self.assertEqual(self.run_once(again), 0)
        self.assertEqual(self.order(again), ["agent", "new-pr"])
        self.assertEqual(again.added_labels(), [mvi.RUNNING, mvi.IMPLEMENTED])


class NextStepTest(unittest.TestCase):
    def test_next_after_a_draft_pr_says_to_approve_again_and_before_it_does_not(self):  # AC5
        after = [
            "Draft PR #3 was created, but status is `COMPLETED` and the test exit code is 1.",
            "Draft PR #3 was created, but status is `BLOCKED: spec unclear` and the test exit code is 0.",
            "Draft PR #3 was created, but status is `BLOCKED: HUMAN_DECISION: pick` and the test exit code is 0.",
            "Draft PR #3 was created, but status is `BLOCKED: OPERATIONAL: no token` and the test exit code is 0.",
        ]
        for text in after:
            with self.subTest(text=text):
                self.assertIn("re-add kagari:approved", classify("report", Blocked(text), "")[1])
        before = ["Claude made no changes (status: BLOCKED: spec unclear)",
                  "Claude made no changes (status: BLOCKED: HUMAN_DECISION: pick)",
                  "Claude made no changes (status: BLOCKED: OPERATIONAL: no token)"]
        for text in before:
            with self.subTest(text=text):
                self.assertNotIn("kagari:approved", classify("commit", Blocked(text), "")[1])
        self.assertEqual(classify("commit", Blocked(before[0]), "")[1], STEPS["test"])


if __name__ == "__main__":
    unittest.main()
