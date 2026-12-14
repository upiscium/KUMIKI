"""#682: a new PR gets one comment when other open KAGARI PRs change the same files."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
from kagari_mvi_overlap import FILE_LIMIT, notify_overlap  # noqa: E402
from kagari_mvi_testkit import FakeRunner, issue, labeled, edited  # noqa: E402


def pull(number, ref):
    return {"number": number, "head": {"ref": ref, "sha": "h%d" % number}, "base": {"sha": "b%d" % number}}


class DummyGit(FakeRunner):
    """Dummy clone: `git diff --name-only` answers from {head sha: files}; `fail` makes a fetch fail."""

    def __init__(self, pulls, files, fail=None):
        super().__init__({("GET", "repos/o/r/pulls?"): pulls}, fail=fail)
        self.files = files

    def __call__(self, args, cwd=None, input=None, timeout=None):
        if args[0] == "git" and "--name-only" in args:
            self.calls.append((list(args), cwd, input))
            return "\0".join(self.files[args[-1].split("...")[1]]) + "\0"
        return super().__call__(args, cwd, input, timeout)


class OverlapTest(unittest.TestCase):
    def check(self, runner, new=pull(70, "kagari/issue-7")):
        logs = []
        worker = mvi.Worker("o/r", run=runner, log=logs.append)
        notify_overlap(worker, "/w", new)
        return [b["body"] for b in runner.api_calls("POST", "repos/o/r/issues/70/comments")], logs

    def test_overlap_gets_one_comment_with_number_and_files(self):
        runner = DummyGit([pull(70, "kagari/issue-7"), pull(60, "kagari/issue-6"), pull(61, "kagari/issue-5")],
                          {"h70": ["README.md", "a.py"], "h60": ["README.md", "b.py"], "h61": ["c.py"]})
        comments, _ = self.check(runner)
        self.assertEqual(len(comments), 1)
        self.assertIn("#60", comments[0])
        self.assertIn("`README.md`", comments[0])
        self.assertNotIn("#61", comments[0])
        self.assertNotIn("a.py", comments[0])
        self.assertIn("先に作られた PR から merge してください", comments[0])

    def test_no_overlap_writes_nothing(self):
        runner = DummyGit([pull(70, "kagari/issue-7"), pull(60, "kagari/issue-6")],
                          {"h70": ["a.py"], "h60": ["b.py"]})
        self.assertEqual(self.check(runner)[0], [])

    def test_more_than_20_files_lists_20_and_the_rest_as_a_count(self):
        files = ["f%02d.py" % i for i in range(25)]
        runner = DummyGit([pull(70, "kagari/issue-7"), pull(60, "kagari/issue-6")], {"h70": files, "h60": files})
        body = self.check(runner)[0][0]
        self.assertEqual(body.count(".py`"), FILE_LIMIT)
        self.assertIn("ほか 5 件", body)

    def test_failure_is_logged_in_one_line_and_does_not_raise(self):
        runner = DummyGit([pull(70, "kagari/issue-7"), pull(60, "kagari/issue-6")],
                          {"h70": ["a"], "h60": ["a"]}, fail={"fetch": "fatal: no\nsuch sha"})
        comments, logs = self.check(runner)
        self.assertEqual(comments, [])
        self.assertEqual(len(logs), 1)
        self.assertNotIn("\n", logs[0])
        self.assertIn("overlap check", logs[0])

    def test_other_branches_are_not_compared(self):
        runner = DummyGit([pull(70, "kagari/issue-7"), pull(60, "feature/x"), pull(61, "kagari/other")],
                          {"h70": ["a.py"], "h60": ["a.py"], "h61": ["a.py"]})
        self.assertEqual(self.check(runner)[0], [])
        self.assertFalse([a for a, _, _ in runner.calls if "--name-only" in a])


class RunOnceContinuesTest(unittest.TestCase):
    def test_failed_comparison_does_not_stop_run_once(self):
        routes = {
            ("GET", "repos/o/r/pulls?state=open&head"): [],  # no PR for this Issue yet
            ("GET", "repos/o/r/pulls?state=open&per_page"): [pull(60, "kagari/issue-6")],
            ("GET", "repos/o/r/issues?"): [issue(7, [mvi.APPROVED])],
            ("GET", "repos/o/r/issues/7/timeline"): [labeled("upiscium")],
            ("GET", "repos/o/r/issues/7"): issue(7, [mvi.APPROVED]),
            ("GET", "repos/o/r/labels"): [], ("GET", "repos/o/r"): {"default_branch": "main"},
            ("POST", "graphql"): edited(None)}
        routes[("POST", "repos/o/r/pulls")] = {"number": 70, "html_url": "u", "head": {"ref": "kagari/issue-7", "sha": "h"},
                                               "base": {"sha": "b"}}
        runner = FakeRunner(routes, fail={"fetch --no-tags": "boom"})
        logs = []
        with tempfile.TemporaryDirectory() as tmp:
            code = mvi.Worker("o/r", run=runner, log=logs.append).run_once(["upiscium"], tmp)
        self.assertEqual(code, 0, logs)
        self.assertTrue(any("overlap check" in m for m in logs))
        self.assertIn(mvi.IMPLEMENTED, runner.added_labels())
        self.assertTrue(any("test" in b["body"].lower() for b in runner.api_calls("POST", "repos/o/r/issues/70/comments")))
