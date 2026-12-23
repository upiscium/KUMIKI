"""Tests for `mutation-once` (ADR-0019): the mutants, which PR gets a report, and a real run of a small test
suite on real files (only sudo and the GitHub API are replaced)."""
import ast
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_mutants as mutants  # noqa: E402
import kagari_mvi_mutation as mutation  # noqa: E402
from kagari_mvi_testkit import issue  # noqa: E402

CALC = "def clamp(x, top):\n    if x > top:\n        return top\n    return x\n\n\ndef unused(x):\n    return x + 1\n"
SUITE = ("import unittest\nfrom calc import clamp\n\n\nclass T(unittest.TestCase):\n    def test_clamp(self):\n"
         "        self.assertEqual((clamp(5, 3), clamp(2, 3)), (3, 2))\n\n\nunittest.main()\n")


def after(text, lines=None):
    """[(before, after)] of the mutants of a text."""
    return [(m.before, m.after) for m in mutants.of_file("a.py", text, lines or set(range(1, 100)))]


class MutantTest(unittest.TestCase):
    def test_each_kind_of_mutant(self):
        for text, expected in (
                ("x = a == b\n", [("a == b", "a != b")]), ("x = a < b <= c\n", [("a < b <= c", "a <= b <= c"), ("a < b <= c", "a < b < c")]),
                ("x = a is None\n", [("a is None", "a is not None")]), ("x = a not in b\n", [("a not in b", "a in b")]),
                ("x = a and b\n", [("a and b", "a or b")]), ("x = not a\n", [("not a", "a")]), ("x = a - b\n", [("a - b", "a + b")]),
                ("x = True\n", [("True", "False")]), ("x = 7\n", [("7", "8")]), ("save(a)\n", [("save(a)", "pass")]),
                ("def f():\n    return a\n", [("return a", "return None")])):
            with self.subTest(text=text):
                self.assertEqual(after(text), expected)

    def test_what_is_not_mutated(self):
        for text in ("'''Doc.'''\n", "x = 'a' + b\n", "x = a + ['b'] + c\n", "log(a)\n", "self.log(a)\n", "x = f'{a:3}'\n",
                     "def f():\n    return None\n", "def f():\n    return\n", "if __name__ == '__main__':\n    main()\n",
                     "x: Literal[1]\n", "def f(x: Literal[1]) -> Literal[2]:\n    pass\n", "def broken(:\n", "x = 1\r\n", "\ufeffx = 1\n"):
            with self.subTest(text=text):
                self.assertEqual(after(text), [])

    def test_only_the_replaced_code_differs_and_the_file_still_parses(self):
        text = "a = '日本語'; b = (c\n     == d)  # note\nif not (e or f):\n    g = [\n        h > 1,\n    ]\n"
        found = mutants.of_file("a.py", text, {1, 2, 3, 4, 5})
        self.assertEqual(len(found), 5)
        for mutant in found:
            ast.parse(mutant.text)
            self.assertIn(mutant.before, text)
            self.assertEqual(mutant.text, text.replace(mutant.before, "(%s)" % mutant.after, 1))
            self.assertEqual(mutant.original, text)
        self.assertIn("# note", found[0].text)

    def test_only_the_lines_the_pr_changed(self):
        patch = "--- a/x\n+++ b/x\n@@ -1,0 +2 @@ def f():\n+a\n@@ -9,2 +11,3 @@\n+b\n@@ -20,2 +25,0 @@\n-c\n"
        self.assertEqual(mutants.changed_lines(patch), {2, 11, 12, 13})
        self.assertEqual(after("x = 1\ny = 2\n", {2}), [("2", "3")])

    def test_test_files_and_other_languages_are_no_target(self):
        self.assertTrue(all(map(mutants.is_target, ("a.py", "src/latest.py", "kagari_mvi_merge.py"))))
        self.assertFalse(any(map(mutants.is_target, ("a.cpp", "tests/a.py", "x/test_a.py", "a_test.py", "conftest.py", "kagari_mvi_testkit.py"))))

    def test_the_order_covers_the_whole_change_early_and_keeps_every_mutant(self):
        self.assertEqual(mutants.spread([]), [])
        self.assertEqual(mutants.spread(list(range(8))), [0, 4, 2, 6, 1, 3, 5, 7])
        for count in (1, 2, 3, 7, 30, 101):
            self.assertEqual(sorted(mutants.spread(list(range(count)))), list(range(count)))


def without_sudo(args):
    """The command that `sudo -n -u USER -H -- ...` would start."""
    return args[args.index("--") + 1:] if args[0] == "sudo" else args


class MutationOnceTest(unittest.TestCase):
    """A real origin, a real clone and a real test command; one PR on `kagari/issue-7`."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.umask, os.umask(0o022))  # run_mutants sets it, as run_once does
        self.work = os.path.join(temp.name, "work")
        self.clone, origin = os.path.join(self.work, "repos", "o__r"), os.path.join(temp.name, "origin")
        os.makedirs(os.path.dirname(self.clone))
        os.makedirs(os.path.join(self.work, "wt", "o__r"))
        self.git("init", "-q", "-b", "main", origin)
        self.origin = origin
        self.base = self.commit({"README.md": "x\n"})
        self.head = self.commit({"calc.py": CALC, "test_calc.py": SUITE})
        self.git("clone", "-q", origin, self.clone)
        self.logs, self.posted, self.commands = [], [], []
        self.issue = issue(7, [mvi.APPROVED, mvi.REVIEWED])
        self.issue["body"] = "### テストコマンド\n```sh\n%s test_calc.py\n```\n" % sys.executable
        self.comments = [self.passed_report(self.head)]
        self.pull = {"number": 90, "state": "open", "user": {"login": "runner"}, "base": {"sha": self.base},
                     "head": {"sha": self.head, "ref": "kagari/issue-7", "repo": {"full_name": "o/r"}}}

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost"] + list(args), cwd=cwd,
                              capture_output=True, text=True, check=True).stdout

    def commit(self, files):
        for path, text in files.items():
            with open(os.path.join(self.origin, path), "w", encoding="utf-8") as handle:
                handle.write(text)
        self.git("add", "-A", cwd=self.origin)
        self.git("commit", "-q", "-m", "c", cwd=self.origin)
        return self.git("rev-parse", "HEAD", cwd=self.origin).strip()

    @staticmethod
    def passed_report(head, code=0):
        return mvi.TEST_REPORT_PREFIX + ".\n\n- tested commit: `%s`\n- test command: `t` (run)\n- exit code: %d\n" % (head, code)

    def run_command(self, args, cwd=None, input=None, timeout=None):
        self.commands.append(list(args))
        if mvi.AgentSteps.kill_agent_processes.__globals__["KILL_SCRIPT"] in args:
            return ""  # it looks at every process of the machine
        return mvi.subprocess_runner(without_sudo(list(args)), cwd=cwd, input=input, timeout=timeout)

    def once(self, pr=None, minutes=5):
        worker = mvi.Worker("o/r", run=self.run_command, log=self.logs.append)
        worker.slots_path = os.path.join(self.work, "no-slots-file")
        answers = {"user": {"login": "runner"}, "repos/o/r/pulls?state=open": [self.pull], "repos/o/r/pulls/90": self.pull,
                   "repos/o/r/issues/7": self.issue}
        worker.api = lambda method, path, body=None: answers[path]
        worker.api_pages = lambda path: ([{"user": {"login": "runner"}, "body": b} for b in self.comments]
                                         if path.endswith("/comments") else answers[path])
        worker.comment = lambda number, body: self.posted.append((number, body))
        return worker.mutation_once(self.work, pr, minutes)

    def started(self):
        return [args for args in self.commands if any(mutation.NO_PYC in arg for arg in args)]

    def test_the_report_counts_what_the_tests_notice_and_lists_what_they_do_not(self):
        self.assertEqual(self.once(), 0, self.logs)
        ((number, body),) = self.posted
        self.assertEqual(number, 90)
        self.assertTrue(body.startswith(mutation.PREFIX))
        for text in ("- head: `%s`" % self.head, "テストが気づいた変異: 2 / 6（変異の候補は 6 件。すべて実行した）",
                     "- `calc.py:2`：`x > top` → `x >= top`", "- `calc.py:8`：`x + 1` → `x - 1`", "等価な変異"):
            self.assertIn(text, body)
        self.assertNotIn("`return top`", body)  # the tests notice that one
        self.assertEqual(len(self.started()), 7)  # the unchanged one first, then one per mutant
        self.assertEqual(os.listdir(os.path.join(self.work, "wt", "o__r")), [])
        self.assertEqual(self.git("worktree", "list", cwd=self.clone).count("\n"), 1)

    def test_the_tests_and_the_mutants_are_run_and_written_as_the_agent_user(self):
        self.once()
        for args in self.commands:
            if args[0] != "git":
                self.assertEqual(args[:6], ["sudo", "-n", "-u", "kagari-agent", "-H", "--"])
        self.assertEqual(sum(mutation.WRITE in args for args in self.commands), 12)  # each mutant, then the original again
        self.assertTrue(all("KAGARI_RUN=o__r:7:mutate:" in " ".join(args) for args in self.started()))

    def test_a_mutant_that_never_ends_counts_as_noticed(self):
        loop = "def f(n):\n    while n > 0:\n        n = n - 1\n    return 0\n"
        head = self.commit({"calc.py": loop, "test_calc.py": "from calc import f\nassert f(1) == 0\n"})
        self.pull["head"]["sha"], self.comments = head, [self.passed_report(head)]
        with mock.patch.object(mutation, "MIN_TIMEOUT", 1):
            self.assertEqual(self.once(), 0, self.logs)
        self.assertNotIn("`n - 1` → `n + 1`", self.posted[0][1])

    def test_the_limits_of_count_and_time_are_said_in_the_report(self):
        with mock.patch.object(mutation, "MAX_MUTANTS", 2):
            self.once()
        self.assertIn(" / 2（変異の候補は 6 件。上限の 2 件まで実行した）", self.posted[0][1])
        self.posted = []
        self.once(minutes=0)
        self.assertIn("気づいた変異: 0 / 0（変異の候補は 6 件。0 分の上限まで実行した。テスト 1 回が長く、1 件も実行できなかった", self.posted[0][1])

    def test_a_test_that_fails_without_a_mutant_gives_no_report(self):
        self.issue["body"] = self.issue["body"].replace("test_calc.py", "absent.py")
        self.assertEqual(self.once(), 1)
        self.assertEqual(self.posted, [])
        self.assertTrue(any("the test fails (exit 2) on the unchanged head" in line for line in self.logs), self.logs)
        self.assertEqual(os.listdir(os.path.join(self.work, "wt", "o__r")), [])

    def test_a_pr_that_is_not_ready_for_it_is_skipped_and_nothing_is_run(self):
        done = mutation.report(self.head, "t", 1, [], 1.0, "w")
        body = self.issue["body"]
        cases = {"already has a report": dict(comments=[self.passed_report(self.head), done]),
                 "no passing runner test": dict(comments=[self.passed_report(self.head, 1)]),
                 "no passing runner test result": dict(comments=[self.passed_report("0ld")]),
                 "running or blocked": dict(labels=[mvi.RUNNING]), "declares secrets": dict(body=body + "\n### 秘密情報\n- API_TOKEN\n"),
                 "no test command": dict(body="x"), "no Python code": dict(base=self.head)}
        for reason, case in cases.items():
            with self.subTest(reason=reason):
                self.logs, self.commands = [], []
                self.comments = case.get("comments", [self.passed_report(self.head)])
                self.issue = dict(issue(7, case.get("labels", [mvi.REVIEWED])), body=case.get("body", body))
                self.pull["base"]["sha"] = case.get("base", self.base)
                self.assertEqual(self.once(), 0)
                self.assertTrue(any(reason in line for line in self.logs), self.logs)
                self.assertEqual((self.posted, self.started()), ([], []))

    def test_only_prs_of_the_runner_itself(self):
        for change in ({"user": {"login": "eve"}}, {"head": dict(self.pull["head"], ref="feature")},
                       {"head": dict(self.pull["head"], repo={"full_name": "eve/r"})}):
            pull, self.pull = self.pull, dict(self.pull, **change)
            self.assertEqual((self.once(), self.once(pr=90)), (0, 0))
            self.assertEqual((self.posted, self.commands), ([], []))
            self.pull = pull


class CliAndReadmeTest(unittest.TestCase):
    def test_the_cli_and_that_the_service_does_not_call_it(self):
        args = mvi.parse_args(["mutation-once", "--repo", "o/r", "--workdir", "/w", "--pr", "12"])
        self.assertEqual((args.command, args.pr, args.minutes), ("mutation-once", 12, mutation.MINUTES_DEFAULT))
        import kagari_mvi_service as service
        self.assertNotIn("mutation", service.loop("kagari", "/etc/kagari-mvi/targets"))

    def test_the_readme_describes_it(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "README.md"), encoding="utf-8") as handle:
            section = handle.read().split("\n## `mutation-once` の動作", 1)[1].split("\n## ", 1)[0]
        for word in ("ADR-0019", "合否・Ready・merge には使いません", "timer からは呼びません", "%d 件" % mutation.MAX_MUTANTS,
                     "%d 分" % mutation.MINUTES_DEFAULT, "秘密情報", "等価な変異"):
            self.assertIn(word, section)


if __name__ == "__main__":
    unittest.main()
