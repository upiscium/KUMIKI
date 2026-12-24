"""Tests for `mutation-once` (ADR-0019): the mutants, which PR gets a report, and a real run of a small test
suite on real files (only sudo and the GitHub API are replaced)."""
import ast
import os
import pathlib
import pwd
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

ME = pwd.getpwuid(os.getuid()).pw_name  # plays the agent user: a real user, since `find -user` checks the name
CALC = "def clamp(x, top):\n    if x > top:\n        return top\n    return x\n\n\ndef unused(x):\n    return x + 1\n"
SUITE = ("import unittest\nfrom calc import clamp\n\n\nclass T(unittest.TestCase):\n    def test_clamp(self):\n"
         "        self.assertEqual((clamp(5, 3), clamp(2, 3)), (3, 2))\n\n\nunittest.main()\n")


def after(text, lines=None):
    """[(before, after)] of the mutants of a text."""
    found = mutants.of_file("a.py", text, lines or set(range(1, 100)))
    return None if found is None else [(mutants.built(m)[0], m.after) for m in found]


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
                     "logger.exception(a)\n", "x: Literal[1]\n", "def f(x: Literal[1]) -> Literal[2]:\n    pass\n"):
            with self.subTest(text=text):
                self.assertEqual(after(text), [])
        for text in ("def broken(:\n", "x = 1\r\n", "\ufeffx = 1\n", "x = %s\n" % "+".join(["a"] * 5000)):  # not read at all
            self.assertIsNone(after(text), text[:20])

    def test_only_the_main_guard_is_left_out_not_every_if_with_a_name(self):
        self.assertEqual(after("if type(a).__name__ == 'A':\n    save(a)\nelse:\n    wipe(a)\n"),
                         [("type(a).__name__ == 'A'", "type(a).__name__ != 'A'"), ("save(a)", "pass"), ("wipe(a)", "pass")])

    def test_a_condition_added_inside_a_long_expression(self):
        text = "x = (a == 1\n     and b\n     and c > 2)\n"
        self.assertEqual(after(text, {3}), [("a == 1\n     and b\n     and c > 2", "a == 1 and b and c > 2".replace("and", "or")),
                                            ("c > 2", "c >= 2"), ("2", "3")])
        self.assertEqual([m.line for m in mutants.of_file("a.py", text, {3})], [3, 3, 3])

    def test_only_the_replaced_code_differs_and_the_file_still_parses(self):
        text = "a = '日本語'; b = (c\n     == d)  # note\nif not (e or f):\n    g = [\n        h > 1,\n    ]\n"
        found = mutants.of_file("a.py", text, {1, 2, 3, 4, 5})
        self.assertEqual(len(found), 5)
        for mutant in found:
            before, made = mutants.built(mutant)
            ast.parse(made)
            self.assertIn(before, text)
            self.assertEqual(made, text.replace(before, "(%s)" % mutant.after, 1))

    def test_only_the_lines_the_pr_changed(self):
        patch = "--- a/x\n+++ b/x\n@@ -1,0 +2 @@ def f():\n+a\n@@ -9,2 +11,3 @@\n+b\n@@ -20,2 +25,0 @@\n-c\n"
        self.assertEqual(mutants.changed_lines(patch), {2, 11, 12, 13})
        self.assertEqual(after("x = 1\ny = 2\n", {2}), [("2", "3")])

    def test_test_files_and_other_languages_are_no_target(self):
        self.assertTrue(all(map(mutants.is_target, ("a.py", "src/latest.py", "kagari_mvi_merge.py"))))
        for path in ("a.cpp", "tests/a.py", "x/test_a.py", "a_test.py", "conftest.py", "kagari_mvi_testkit.py", "app/tests.py",
                     "foo_tests.py", "integration_tests/a.py", "Tests/a.py", "src/testing/a.py", "testutils.py", "specs/a.py"):
            self.assertFalse(mutants.is_target(path), path)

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
        self.logs, self.posted, self.commands, self.kills, self.seen, self.others = [], [], [], [], [], []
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
            self.kills.append(list(args[-2:]))
            return ""  # it looks at every process of the machine
        if any(arg.startswith(mutation.QUIET) for arg in args):  # what this run sees
            where = args[args.index("sh", args.index("sh") + 1) + 1]
            self.seen.append({path.name: path.read_text(encoding="utf-8") for path in map(pathlib.Path(where).joinpath, ("calc.py", "more.py"))
                              if path.exists()})
        return mvi.subprocess_runner(without_sudo(list(args)), cwd=cwd, input=input, timeout=timeout)

    def once(self, pr=None, minutes=5):
        worker = mvi.Worker("o/r", run=self.run_command, log=self.logs.append, agent_user=ME)
        worker.slots_path = os.path.join(self.work, "no-slots-file")
        answers = {"user": {"login": "runner"}, "repos/o/r/pulls?state=open": self.others + [self.pull], "repos/o/r/pulls/90": self.pull,
                   "repos/o/r/issues/7": self.issue}
        worker.api = lambda method, path, body=None: answers[path]
        worker.api_pages = lambda path: ([{"user": {"login": "runner"}, "body": b} for b in self.comments]
                                         if path.endswith("/comments") else answers[path])
        worker.comment = lambda number, body: self.posted.append((number, body))
        return worker.mutation_once(self.work, pr, minutes)

    def started(self):
        return [args for args in self.commands if any(arg.startswith(mutation.QUIET) for arg in args)]

    def test_the_report_counts_what_the_tests_notice_and_lists_what_they_do_not(self):
        self.assertEqual(self.once(), 0, self.logs)
        ((number, body),) = self.posted
        self.assertEqual(number, 90)
        self.assertTrue(body.startswith(mutation.PREFIX))
        for text in ("- head: `%s`" % self.head, "テストが気づいた変異: 2 / 6（変異の候補は 6 件。すべて実行した）",
                     "- `calc.py:2`：`x > top` → `x >= top`", "- `calc.py:8`：`x + 1` → `x - 1`", "等価な変異"):
            self.assertIn(text, body)
        self.assertNotIn("`return top`", body)  # the tests notice that one
        self.assertEqual(len(self.started()), 8)  # the unchanged head, one per mutant, the unchanged head again
        self.assertEqual(os.listdir(os.path.join(self.work, "wt", "o__r")), [])
        self.assertEqual(self.git("worktree", "list", cwd=self.clone).count("\n"), 1)

    def test_the_tests_and_the_mutants_are_run_and_written_as_the_agent_user(self):
        self.once()
        for args in self.commands:
            if args[0] != "git":
                self.assertEqual(args[:6], ["sudo", "-n", "-u", ME, "-H", "--"])
        self.assertEqual(sum(mutation.WRITE in args for args in self.commands), 6)
        self.assertTrue(all("KAGARI_RUN=o__r:7:mutate:" in " ".join(args) for args in self.started()))

    def new_head(self, files):
        head = self.commit(files)
        self.pull["head"]["sha"], self.comments = head, [self.passed_report(head)]

    def test_each_run_has_one_mutant_and_what_it_starts_is_stopped(self):
        more = "def g(x):\n    return x\n"
        self.new_head({"more.py": more, "test_calc.py": SUITE.replace("import clamp", "import clamp; import more")})
        self.assertEqual(self.once(), 0, self.logs)
        self.assertEqual((self.seen[0], self.seen[-1]), ({"calc.py": CALC, "more.py": more},) * 2)
        for files in self.seen[1:-1]:
            self.assertEqual((files["calc.py"] != CALC) + (files["more.py"] != more), 1)
        self.assertEqual(len(self.seen), 9)
        (mark,) = {kill[1] for kill in self.kills}
        self.assertEqual((len(self.kills), {kill[0] for kill in self.kills}), (9, {"exact"}))
        self.assertTrue(all("KAGARI_RUN=" + mark in args for args in self.started()))

    def test_what_a_run_leaves_in_the_checkout_does_not_fail_the_next(self):
        self.new_head({"test_calc.py": "import os\nfrom calc import clamp\nos.mkdir('out')\n"})  # asserts nothing
        self.assertEqual(self.once(), 0, self.logs)
        self.assertIn("気づいた変異: 0 / 6", self.posted[0][1])

    def test_what_a_run_leaves_elsewhere_gives_no_count_at_all(self):
        left = os.path.join(self.work, "left")
        self.new_head({"test_calc.py": "import os\nfrom calc import clamp\nif clamp(5, 3) != 3:\n    os.mkdir(%r)\n" % left
                       + "assert not os.path.exists(%r)\n" % left})
        self.assertEqual(self.once(), 1)
        self.assertEqual(self.posted, [])
        self.assertTrue(any("after the mutants" in line for line in self.logs), self.logs)

    def test_output_that_is_not_utf_8_is_no_problem(self):
        self.new_head({"test_calc.py": "import sys\nfrom calc import clamp\nsys.stdout.buffer.write(b'\\xff')\nassert clamp(5, 3) == 3\n"})
        self.assertEqual(self.once(), 0, self.logs)
        self.assertEqual(len(self.posted), 1)

    def test_files_that_cannot_be_read_are_named_and_the_rest_is_reported(self):
        for name, data in (("latin.py", b"x = '\xe9'\n"), ("dos.py", b"x = 1\r\n"), ("broken.py", b"def (\n")):
            with open(os.path.join(self.origin, name), "wb") as handle:
                handle.write(data)
        self.new_head({"README.md": "y\n"})
        self.assertEqual(self.once(), 0, self.logs)
        self.assertIn("- 読めず、調べていないファイル: `broken.py`、`dos.py`、`latin.py`", self.posted[0][1])
        self.assertIn("変異の候補は 6 件", self.posted[0][1])

    def test_only_the_changed_lines_of_a_renamed_file(self):
        self.pull["base"]["sha"] = self.head
        os.rename(os.path.join(self.origin, "calc.py"), os.path.join(self.origin, "calc2.py"))
        self.new_head({"calc2.py": CALC.replace("x + 1", "x + 5"), "test_calc.py": SUITE.replace("from calc", "from calc2")})
        self.assertEqual(self.once(), 0, self.logs)
        self.assertIn("気づいた変異: 0 / 3（変異の候補は 3 件", self.posted[0][1])

    def test_a_pr_that_fails_does_not_keep_the_next_one_from_its_report(self):
        self.others = [dict(self.pull, number=80)]
        real, calls = mvi.Worker.mutants_of, []

        def first_fails(worker, *args):
            calls.append(args)
            if len(calls) == 1:
                raise ValueError("odd PR")
            return real(worker, *args)
        with mock.patch.object(mvi.Worker, "mutants_of", first_fails):
            self.assertEqual(self.once(), 0)
        self.assertTrue(any("PR #80 failed: odd PR" in line for line in self.logs), self.logs)
        self.assertEqual([number for number, _ in self.posted], [90])

    def test_a_mutant_that_never_ends_counts_as_noticed(self):
        loop = "def f(n):\n    while n > 0:\n        n = n - 1\n    return 0\n"
        self.new_head({"calc.py": loop, "test_calc.py": "from calc import f\nassert f(1) == 0\n"})
        with mock.patch.object(mutation, "MIN_TIMEOUT", 1):
            self.assertEqual(self.once(), 0, self.logs)
        self.assertNotIn("`n - 1` → `n + 1`", self.posted[0][1])

    def test_the_limits_of_count_and_time_are_said_in_the_report(self):
        with mock.patch.object(mutation, "MAX_MUTANTS", 2):
            self.once()
        self.assertIn(" / 2（変異の候補は 6 件。上限の 2 件まで実行した）", self.posted[0][1])
        self.posted, clock = [], iter([0, 0, 1, 1, 299])  # the deadline, the unchanged run, one mutant, no time for another
        with mock.patch.object(mutation, "time", mock.Mock(monotonic=lambda: next(clock))):
            self.assertEqual(self.once(), 0, self.logs)
        self.assertIn(" / 1（変異の候補は 6 件。5 分の上限まで実行した）", self.posted[0][1])

    def test_no_time_for_one_mutant_gives_no_report_and_the_next_pr_is_tried(self):
        self.others = [dict(self.pull, number=80)]
        self.assertEqual(self.once(minutes=0), 0)
        self.assertEqual(self.posted, [])
        self.assertEqual([line.split(" is too short")[0][-11:] for line in self.logs if "no mutant was run" in line], ["--minutes 0"] * 2)
        self.assertEqual(os.listdir(os.path.join(self.work, "wt", "o__r")), [])

    def test_a_head_with_a_report_gets_another_only_when_the_pr_is_named(self):
        with mock.patch.object(mutation, "MAX_MUTANTS", 2):
            self.once()
        self.comments.append(self.posted.pop()[1])
        self.assertEqual((self.once(), self.posted), (0, []))
        self.assertEqual(self.once(pr=90), 0, self.logs)
        self.assertIn(" / 6（変異の候補は 6 件。すべて実行した）", self.posted[0][1])

    def test_a_test_that_fails_without_a_mutant_gives_no_report(self):
        self.issue["body"] = self.issue["body"].replace("test_calc.py", "absent.py")
        self.assertEqual(self.once(), 1)
        self.assertEqual(self.posted, [])
        self.assertTrue(any("the test fails on the unchanged head" in line for line in self.logs), self.logs)
        self.assertEqual(os.listdir(os.path.join(self.work, "wt", "o__r")), [])

    def test_a_pr_that_is_not_ready_for_it_is_skipped_and_nothing_is_run(self):
        done = mutation.report(self.head, "t", 1, [], 1.0, "w", [])
        body = self.issue["body"]
        cases = {"already has a report": dict(comments=[self.passed_report(self.head), done]),
                 "no passing runner test": dict(comments=[self.passed_report(self.head, 1)]),
                 "no passing runner test result": dict(comments=[self.passed_report("0ld")]),
                 "running or blocked": dict(labels=[mvi.RUNNING]), "declares secrets": dict(body=body + "\n### 秘密情報\n- API_TOKEN\n"),
                 "no test command": dict(body="x"), "no mutant for the Python lines": dict(base=self.head)}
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
