"""Tests for the oracle (#693, ADR-0016 b-1): `.kumiki/oracle/` is read from the default branch of a real
git repository, never from the PR branch or the work tree, and goes to the reviewer before the Issue body."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_exec as ex  # noqa: E402
import kagari_mvi_oracle as oracle  # noqa: E402
from kagari_mvi_testkit import REVIEW_BODY, issue, stream, labeled, edited, FakeRunner  # noqa: E402

ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@x", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
NEVER = "# Never\n- N1: never delete the audit log.\n"
INDEX = "# Oracle\n- never.md: what no change may do\n"
TSUMGI_REPLY = json.dumps({"choices": [{"message": {"content": "AC1: PASS — x\nAC2: PASS — y"}}]})


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd] + list(args), env=ENV, check=True, capture_output=True,
                          text=True).stdout.strip()


def write(root, name, text):
    path = os.path.join(root, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def commit(root, message, files):
    for name, text in files.items():
        write(root, name, text)
    git(root, "add", "-A", "-f")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


class Repos:
    """origin: `main` with an oracle and a PR branch that rewrites it; `clone` is the runner's clone."""

    def __init__(self, tmp, with_oracle=True, clone=None):
        self.origin, self.clone = os.path.join(tmp, "origin"), clone or os.path.join(tmp, "clone")
        os.makedirs(self.origin)
        git(self.origin, "init", "-q", "-b", "main")
        commit(self.origin, "first", {"src/a.py": "a\n"})
        self.oracle_commit = None
        if with_oracle:
            self.oracle_commit = commit(self.origin, "oracle", {
                ".kumiki/oracle/oracle.md": INDEX, ".kumiki/oracle/never.md": NEVER,
                ".kumiki/oracle/sub/glossary.md": "term\n", ".kumiki/oracle/secret.local.md": "PRIVATE CLAUSE\n",
                ".kumiki/oracle/sub/more.local.md": "PRIVATE TOO\n", ".kumiki/oracle/.gitignore": "*.local.md\n",
                ".kumiki/other.md": "not the oracle\n"})
        self.main = commit(self.origin, "later, outside the oracle", {"src/b.py": "b\n"})
        os.makedirs(os.path.dirname(self.clone), exist_ok=True)
        subprocess.run(["git", "clone", "-q", self.origin, self.clone], env=ENV, check=True)
        git(self.origin, "checkout", "-q", "-b", "kagari/issue-7")  # the PR rewrites the oracle for itself
        self.pr_head = commit(self.origin, "pr", {".kumiki/oracle/never.md": "# Never\n(nothing is forbidden)\n",
                                                  ".kumiki/oracle/added.md": "PR ONLY\n"})
        git(self.origin, "checkout", "-q", "main")

    def load(self, branch="main"):
        return oracle.load(ex.subprocess_runner, self.clone, branch)


class LoadTest(unittest.TestCase):
    def test_reads_the_default_branch_not_the_pr_branch_or_the_work_tree(self):  # AC2
        with tempfile.TemporaryDirectory() as tmp:
            repos = Repos(tmp)
            before = repos.load()
            self.assertEqual(dict(before["files"])[".kumiki/oracle/never.md"], NEVER)
            # The runner's clone now has the PR branch checked out, with one more uncommitted edit on top.
            git(repos.clone, "fetch", "-q", "origin")
            git(repos.clone, "checkout", "-q", "-B", "kagari/issue-7", "origin/kagari/issue-7")
            write(repos.clone, ".kumiki/oracle/never.md", "WORK TREE EDIT\n")
            write(repos.clone, ".kumiki/oracle/untracked.md", "UNTRACKED\n")
            self.assertIn("(nothing is forbidden)", git(repos.clone, "show", "HEAD:.kumiki/oracle/never.md"))
            self.assertEqual(repos.load(), before)  # the PR branch and the work tree change nothing
            self.assertNotEqual(repos.load("kagari/issue-7"), before)  # the reader does see what a branch holds
            # A change on the default branch itself is seen after the reader's own fetch.
            changed = commit(repos.origin, "main changes the oracle", {".kumiki/oracle/never.md": NEVER + "- N2\n"})
            after = repos.load()
            self.assertEqual(dict(after["files"])[".kumiki/oracle/never.md"], NEVER + "- N2\n")
            self.assertEqual(after["version"], changed)

    def test_local_md_and_gitignore_are_not_read(self):  # AC3
        with tempfile.TemporaryDirectory() as tmp:
            repos = Repos(tmp)
            committed = git(repos.origin, "ls-tree", "-r", "--name-only", "main", "--", ".kumiki/")
            for name in ("secret.local.md", "sub/more.local.md", ".gitignore"):  # they are on main, and still skipped
                self.assertIn(".kumiki/oracle/" + name, committed)
            loaded = repos.load()
            self.assertEqual([path for path, _ in loaded["files"]], [  # the index first; nothing outside oracle/
                ".kumiki/oracle/oracle.md", ".kumiki/oracle/never.md", ".kumiki/oracle/sub/glossary.md"])
            self.assertNotIn("PRIVATE", json.dumps(loaded))
            self.assertNotIn("*.local.md", json.dumps(loaded))
        for path, skip in ((".kumiki/oracle/x.local.md", True), (".kumiki/oracle/a/.gitignore", True),
                           (".kumiki/oracle/local.md", False), (".kumiki/oracle/gitignore.md", False)):
            self.assertEqual(oracle.skipped(path), skip, path)

    def test_version_is_the_last_commit_that_changed_the_oracle(self):  # AC4
        with tempfile.TemporaryDirectory() as tmp:
            repos = Repos(tmp)
            loaded = repos.load()
            self.assertEqual(loaded["version"], repos.oracle_commit)
            self.assertNotEqual(loaded["version"], repos.main)  # main's tip changed other files only
            self.assertEqual(loaded["branch"], "main")

    def test_repository_without_oracle_md_has_no_oracle(self):  # AC6
        with tempfile.TemporaryDirectory() as tmp:
            repos = Repos(tmp, with_oracle=False)
            self.assertIsNone(repos.load())
            commit(repos.origin, "no index", {".kumiki/oracle/never.md": NEVER})
            self.assertIsNone(repos.load())  # files without the index `oracle.md`: still no oracle
            self.assertRaises(ValueError, oracle.load, ex.subprocess_runner, repos.clone, "")
            self.assertRaises(ex.CommandError, repos.load, "no-such-branch")  # an unreadable branch is not "none"


class OracleRunner(FakeRunner):
    """The fake gh/git runner, except that the oracle's own git commands run for real in the clone."""

    def __call__(self, args, cwd=None, input=None, timeout=None):
        joined = " ".join(args)
        if args[0] == "git" and any(key in joined for key in (
                "fetch --no-tags origin refs/heads/", "rev-parse --verify", "ls-tree", " show ", "log -1 --format=%H")):
            self.calls.append((list(args), cwd, input))
            return ex.subprocess_runner(args, cwd=cwd, input=input, timeout=timeout)
        return super().__call__(args, cwd=cwd, input=input, timeout=timeout)


class ReviewInputTest(unittest.TestCase):
    def routes(self, sha="abc123"):
        implemented = issue(7, [mvi.APPROVED, mvi.IMPLEMENTED])
        implemented["body"] = REVIEW_BODY
        return {
            ("GET", "repos/o/r/issues?"): [implemented],
            ("GET", "repos/o/r/pulls?"): [{"number": 70}],
            ("DIFF", "repos/o/r/pulls/70"): "diff --git a/greet.py b/greet.py\n+def greet(): ...\n",
            ("GET", "repos/o/r/pulls/70"): {"number": 70, "head": {"sha": sha, "ref": "kagari/issue-7"},
                                            "base": {"sha": "base123", "ref": "kagari/issue-7",
                                                     "repo": {"default_branch": "main"}}},
            ("GET", "user"): {"login": "runner"},
            ("GET", "repos/o/r/issues/70/comments"): [
                {"user": {"login": "runner"},
                 "body": mvi.TEST_REPORT_PREFIX + "\n- tested commit: `%s`\n- exit code: 0" % sha}],
        }

    def review(self, reviewer, with_oracle=True, grow=None):
        """review-once against a real clone in the work directory; returns (code, runner, repos)."""
        outputs = {"stream-json": stream("AC1: PASS — x\nAC2: PASS — y"), "chat/completions": TSUMGI_REPLY}
        with tempfile.TemporaryDirectory() as workdir:
            repos = Repos(workdir, with_oracle, clone=os.path.join(workdir, "repos", "o__r"))
            if grow:
                commit(repos.origin, "grow", {".kumiki/oracle/big.md": grow})
            runner = OracleRunner(self.routes(repos.pr_head), outputs=outputs)
            worker = mvi.Worker("o/r", run=runner, log=lambda _: None, reviewer=reviewer)
            return worker.review_once(workdir), runner, repos

    @staticmethod
    def sent(runner, reviewer):
        """(rules, prompt) as the reviewer got them."""
        if reviewer == "tsumgi":
            messages = json.loads(next(inp for args, _, inp in runner.calls if args[0] == "curl"))["messages"]
            return messages[0]["content"], messages[1]["content"]
        claude = next((args, inp) for args, _, inp in runner.calls if "stream-json" in args)
        return next(a for a in claude[0] if "independent reviewer" in a), claude[1]

    def test_claude_and_tsumgi_get_every_oracle_file_with_its_name_before_the_issue_body(self):  # AC5
        for reviewer in ("claude", "tsumgi"):
            with self.subTest(reviewer=reviewer):
                code, runner, repos = self.review(reviewer)
                self.assertEqual(code, 0)
                rules, prompt = self.sent(runner, reviewer)
                for name, text in ((".kumiki/oracle/oracle.md", INDEX), (".kumiki/oracle/never.md", NEVER),
                                   (".kumiki/oracle/sub/glossary.md", "term\n")):
                    self.assertIn("--- file: %s ---\n%s" % (name, text), prompt)
                self.assertTrue(prompt.startswith(oracle.HEADING))
                self.assertIn("last changed by commit %s:" % repos.oracle_commit, prompt)
                self.assertLess(prompt.index(oracle.END), prompt.index(ex.ISSUE_BODY_HEADING))
                self.assertLess(prompt.index(ex.ISSUE_BODY_HEADING), prompt.index("Acceptance criteria:\n"))
                # main's version, although the PR (head and base ref `kagari/issue-7`) rewrote the oracle.
                self.assertNotIn("(nothing is forbidden)", prompt)
                self.assertNotIn("PR ONLY", prompt)
                self.assertNotIn("PRIVATE", prompt)
                self.assertEqual(rules, self.base_rules(reviewer) + oracle.REVIEW_RULE)
                self.assertIn(mvi.REVIEWED, runner.added_labels())

    def test_the_added_rule_sends_oracle_breaches_to_deviation_and_keeps_them_out_of_the_ac_lines(self):  # AC5
        rule = " ".join(oracle.REVIEW_RULE.split())
        self.assertIn("If the PR goes against a clause of the oracle (`never.md` and the others), write it under "
                      "DEVIATION and quote the clause with its file name.", rule)
        self.assertIn("The oracle is not a basis for the AC lines", rule)
        self.assertNotIn("{", oracle.REVIEW_RULE)  # appended after REVIEW_RULES.format()

    @staticmethod
    def base_rules(reviewer):
        return ex.REVIEW_RULES.format(access="You cannot read files." if reviewer == "tsumgi" else
                                      "The current directory is a checkout of the PR head; you may only read it.")

    def test_without_an_oracle_the_reviewer_input_and_rules_are_as_before(self):  # AC6
        for reviewer in ("claude", "tsumgi"):
            with self.subTest(reviewer=reviewer):
                code, runner, _ = self.review(reviewer, with_oracle=False)
                self.assertEqual(code, 0)
                rules, prompt = self.sent(runner, reviewer)
                self.assertEqual(rules, self.base_rules(reviewer))
                self.assertTrue(prompt.startswith("%s:\n%s[end of the Issue body]\n\nAcceptance criteria:\n" % (
                    ex.ISSUE_BODY_HEADING, REVIEW_BODY)))
                self.assertNotIn("racle", prompt)
                self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.REVIEWED])

    def test_too_large_oracle_blocks_operational_and_sends_no_review(self):  # AC7
        for reviewer in ("claude", "tsumgi"):
            with self.subTest(reviewer=reviewer):
                code, runner, _ = self.review(reviewer, grow="x" * oracle.MAX_ORACLE_CHARS)
                self.assertEqual(code, 1)
                self.assertFalse(any("stream-json" in args or args[0] == "curl" for args, _, _ in runner.calls))
                self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.BLOCKED])
                self.assertEqual(runner.api_calls("POST", "repos/o/r/issues/70/comments"), [])  # no review comment
                comment = runner.api_calls("POST", "repos/o/r/issues/7/comments")[0]["body"]
                self.assertTrue(comment.startswith("kagari-mvi: blocked [OPERATIONAL] at stage `review`."), comment)
                self.assertIn(oracle.TOO_LARGE, comment)
                self.assertIn("limit %d" % oracle.MAX_ORACLE_CHARS, comment)

    def test_an_oracle_at_the_limit_is_sent_whole(self):  # AC7: the other side of the limit
        used = len(INDEX) + len(NEVER) + len("term\n")
        code, runner, _ = self.review("claude", grow="y" * (oracle.MAX_ORACLE_CHARS - used))
        self.assertEqual(code, 0)
        self.assertIn("y" * (oracle.MAX_ORACLE_CHARS - used), self.sent(runner, "claude")[1])


class RunOnceUnchangedTest(unittest.TestCase):
    def test_run_once_does_not_read_the_oracle_and_its_prompt_is_as_before(self):  # AC6
        target = issue(7, [mvi.APPROVED])
        runner = FakeRunner({
            ("GET", "repos/o/r/issues?"): [target], ("GET", "repos/o/r/issues/7/timeline"): [labeled("upiscium")],
            ("GET", "repos/o/r/issues/7"): target, ("GET", "repos/o/r/pulls?"): [],
            ("GET", "repos/o/r/labels"): [], ("POST", "repos/o/r/pulls"): {"number": 70, "html_url": "https://x/70"},
            ("GET", "repos/o/r"): {"default_branch": "main"}, ("POST", "graphql"): edited(None)})
        with tempfile.TemporaryDirectory() as workdir:
            self.assertEqual(mvi.Worker("o/r", run=runner, log=lambda _: None).run_once(["upiscium"], workdir), 0)
        self.assertFalse([args for args, _, _ in runner.calls if ".kumiki/oracle" in " ".join(args)
                          and args[0] == "git"])
        self.assertFalse(any("ls-tree" in args for args, _, _ in runner.calls))
        prompt = next(inp for args, _, inp in runner.calls if "stream-json" in args)
        self.assertEqual(prompt, "Issue #7: Issue 7\n\n%s\n" % target["body"])
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.IMPLEMENTED])


if __name__ == "__main__":
    unittest.main()
