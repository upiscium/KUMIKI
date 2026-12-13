"""The review diff is built by `git diff base...head` in a dummy clone, not by the GitHub API (#655)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_exec as ex  # noqa: E402
from kagari_mvi_diff import pr_diff  # noqa: E402
from kagari_mvi_testkit import REVIEW_BODY, issue, stream, FakeRunner  # noqa: E402
from test_kagari_mvi_review import ReviewOnceTest  # noqa: E402

ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@x", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd] + list(args), env=ENV, check=True, capture_output=True,
                          text=True).stdout.strip()


def write(root, name, text):
    path = os.path.join(root, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


class Repos:
    """origin (base + head commits) and a clone that has fetched nothing of them yet."""

    def __init__(self, tmp, deleted=301):
        self.origin, self.clone = os.path.join(tmp, "origin"), os.path.join(tmp, "clone")
        os.makedirs(self.origin)
        git(self.origin, "init", "-q", "-b", "main")
        git(self.origin, "config", "uploadpack.allowAnySHA1InWant", "true")
        write(self.origin, "flake.nix", "old\n")
        write(self.origin, "src/keep.py", "keep\n")
        for i in range(deleted):
            write(self.origin, "old/dir%d/f%d.py" % (i % 3, i), "gone %d\n" % i)
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-qm", "base")
        self.base = git(self.origin, "rev-parse", "HEAD")
        if deleted:
            git(self.origin, "rm", "-rqf", "old")
        write(self.origin, "flake.nix", "new\n")
        write(self.origin, "src/added.py", "added\n")
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-qm", "head")
        self.head = git(self.origin, "rev-parse", "HEAD")
        subprocess.run(["git", "clone", "-q", self.origin, self.clone], env=ENV, check=True)


class PrDiffTest(unittest.TestCase):
    def test_301_deletions_make_a_diff_with_paths_only_after_the_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            repos = Repos(tmp)
            calls = []

            def run(args, **kw):
                calls.append(list(args))
                return ex.subprocess_runner(args, **kw)
            diff = pr_diff(run, repos.clone, repos.base, repos.head)
        self.assertFalse(any(a[0] == "gh" for a in calls))  # no API
        self.assertTrue(any("%s...%s" % (repos.base, repos.head) in a for a in calls))
        self.assertTrue(diff.startswith("NOTE: 301 deleted files"))
        self.assertIn("review directory", diff)
        self.assertIn("+new", diff)
        self.assertIn("+added", diff)
        self.assertNotIn("gone 5", diff)  # contents of deleted files are not shown
        self.assertNotIn("-gone", diff)
        self.assertLess(diff.index("+new"), diff.index("Deleted files (paths only)"))
        self.assertLess(diff.index("+added"), diff.index("Deleted files (paths only)"))
        self.assertIn("old/dir0/ (101 files)", diff)

    def test_no_deletion_means_no_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            repos = Repos(tmp, deleted=0)
            diff = pr_diff(ex.subprocess_runner, repos.clone, repos.base, repos.head)
        self.assertNotIn("NOTE", diff)
        self.assertIn("+new", diff)

    def test_unfetchable_base_or_head_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            repos = Repos(tmp, deleted=1)
            for base, head in (("0" * 40, repos.head), (repos.base, "1" * 40)):
                with self.assertRaises(ex.CommandError):
                    pr_diff(ex.subprocess_runner, repos.clone, base, head)


class ReviewDiffTest(ReviewOnceTest):
    """Same fixtures as review-once; the DIFF route stands for what `git diff` prints."""

    def test_diff_is_not_asked_from_the_api_and_a_failed_fetch_blocks_with_the_reason(self):
        runner = FakeRunner(self.routes(), fail={"fetch --no-tags origin base123": "fatal: bad object base123"})
        self.assertEqual(self.run_review(runner), 1)
        self.assertIn(mvi.BLOCKED, runner.added_labels())
        self.assertNotIn(mvi.REVIEWED, runner.added_labels())
        body = runner.api_calls("POST", "repos/o/r/issues/7/comments")[0]["body"]
        self.assertIn("`inputs`", body)
        self.assertIn("bad object base123", body)
        self.assertFalse(any("stream-json" in args for args, _, _ in runner.calls))
        head_runner = FakeRunner(self.routes(), fail={"fetch --no-tags origin abc123": "fatal: bad object abc123"})
        self.assertEqual(self.run_review(head_runner), 1)
        self.assertIn("bad object abc123", head_runner.api_calls("POST", "repos/o/r/issues/7/comments")[0]["body"])

    def test_review_uses_git_diff_not_the_api(self):
        runner = FakeRunner(self.routes(), outputs={"stream-json": stream("AC1: PASS — x\nAC2: PASS — y")})
        self.run_review(runner)
        self.assertFalse(any("diff" in a[5] for a, _, _ in runner.calls if a[:2] == ["gh", "api"]))
        joined = [" ".join(a) for a, _, _ in runner.calls]
        self.assertTrue(any("diff --no-ext-diff --find-renames --diff-filter=d base123...abc123" in j for j in joined))

    def test_tsumgi_gets_the_same_diff_as_claude(self):
        routes = self.routes()
        routes[("DIFF", "repos/o/r/pulls/70")] = "diff --git a/flake.nix b/flake.nix\n+new\n"
        claude = FakeRunner(routes, outputs={"stream-json": stream("AC1: PASS — x")})
        self.run_review(claude)
        tsumgi = FakeRunner(routes, outputs={"chat/completions": json.dumps(
            {"choices": [{"message": {"content": "AC1: PASS — x"}}]})})
        self.run_tsumgi(tsumgi)
        sent = next(inp for a, _, inp in tsumgi.calls if a[0] == "curl")
        asked = next(inp for a, _, inp in claude.calls if "stream-json" in a)
        for text in (sent, asked):
            self.assertIn("diff --git a/flake.nix b/flake.nix\\n+new\\n" if text is sent else
                          "diff --git a/flake.nix b/flake.nix\n+new\n", text)

    def test_cut_keeps_edits_before_the_deleted_list(self):
        routes = self.routes()
        diff = ("NOTE: 9 deleted files\n" "diff --git a/flake.nix b/flake.nix\n+EDIT-KEPT\n"
                + "+" + "y" * ex.MAX_DIFF_CHARS + "\nDeleted files (paths only):\nold/ (9 files)\n")
        routes[("DIFF", "repos/o/r/pulls/70")] = diff
        runner = FakeRunner(routes, outputs={"stream-json": stream("AC1: PASS — x")})
        self.run_review(runner)
        prompt = next(inp for a, _, inp in runner.calls if "stream-json" in a)
        self.assertIn("EDIT-KEPT", prompt)
        self.assertIn("diff truncated", prompt)
        self.assertNotIn("Deleted files (paths only)", prompt)


del ReviewOnceTest  # only the subclass runs here


if __name__ == "__main__":
    unittest.main()
