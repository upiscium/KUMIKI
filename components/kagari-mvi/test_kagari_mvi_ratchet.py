"""Tests for the existing-test check of `merge-once` (ADR-0018): what counts as a deleted or changed test,
against real git repositories, and that merge-once asks a human instead of judging or merging."""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_merge as merge  # noqa: E402
import kagari_mvi_ratchet as ratchet  # noqa: E402
from test_kagari_mvi_merge import HEAD, TEST_REPORT, MergeBase, review  # noqa: E402

PY = '''"""Doc."""
import os
from real import load

LIMIT = 3


class CalcTest(unittest.TestCase):
    """The calculator."""

    def setUp(self):
        self.x = load()

    def test_add(self):
        """Adds."""
        self.assertEqual(add(1, 2), 3)  # exact

    def test_sub(self):
        self.assertEqual(sub(3, 2), 1)
'''


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-C", cwd] + list(args),
                          capture_output=True, text=True, check=True).stdout


class PathTest(unittest.TestCase):
    def test_test_files_are_told_by_their_path(self):
        for path in ("tests/unit/data.json", "test/a.cpp", "src/__tests__/x.ts", "pkg/test_a.py", "a_test.go", "a.test.ts",
                     "a.spec.js", "src/FooTest.java", "conftest.py", "kagari_mvi_testkit.py", "spec/a_helper.rb", "Tests/A.swift"):
            self.assertTrue(ratchet.is_test_file(path), path)
        for path in ("src/latest.py", "src/contest.py", "docs/test-plan.md", "docs/specs/api.md", "tests/README.md",
                     "src/attestation.rs", "inspect.py", "README.md"):
            self.assertFalse(ratchet.is_test_file(path), path)


class PythonTest(unittest.TestCase):
    def found(self, old, new, source=PY):
        self.assertIn(old, source)
        return ratchet.python_findings(source, source.replace(old, new, 1))

    def test_additions_comments_docstrings_and_layout_are_no_change(self):
        more = "\n    def test_mul(self):\n        self.assertEqual(mul(2, 2), 4)\n\n\nclass NewTest(unittest.TestCase):\n" \
               "    def setUp(self):\n        pass\n"
        self.assertEqual(ratchet.python_findings(PY, PY + more), [])
        self.assertEqual(self.found("import os\n", "import os\nimport sys\nfrom real import dump\n"), [])
        self.assertEqual(self.found("from real import load", "from real import (load,\n                  dump)"), [])
        self.assertEqual(self.found("  # exact", "  # really exact"), [])
        self.assertEqual(self.found('"""Adds."""', '"""Adds two numbers."""'), [])

    def test_a_deleted_a_loosened_and_a_skipped_test_are_found(self):
        self.assertEqual(ratchet.python_findings(PY, PY.split("    def test_sub")[0]), ["テスト `CalcTest.test_sub` が無くなった"])
        changed = ["テスト `CalcTest.test_add` が変わった"]
        self.assertEqual(self.found("assertEqual(add(1, 2), 3)", "assertTrue(add(1, 2))"), changed)
        self.assertEqual(self.found("    def test_add", "    @unittest.skip('later')\n    def test_add"), changed)
        self.assertEqual(self.found('"""Adds."""\n', '"""Adds."""\n        return\n'), changed)
        self.assertEqual(self.found("test_add", "check_add"), ["テスト `CalcTest.test_add` が無くなった"])
        self.assertEqual(ratchet.python_findings(PY, PY + "\n    def test_add(self):\n        pass\n"), changed)  # it is replaced

    def test_what_the_existing_tests_stand_on_is_found(self):
        self.assertEqual(self.found("LIMIT = 3", "LIMIT = 300"), ["テストの部品 `LIMIT` が変わった"])
        self.assertEqual(self.found("self.x = load()", "self.x = None"), ["テストの部品 `CalcTest.setUp` が変わった"])
        self.assertEqual(self.found("from real", "from fake"), ["テストの部品 `import load` が変わった"])
        self.assertEqual(self.found("class CalcTest(unittest.TestCase)", "class CalcTest(object)"), ["テスト `CalcTest` が変わった"])

    def test_an_addition_that_acts_on_the_existing_tests_is_found(self):
        self.assertEqual(self.found("LIMIT = 3\n", "LIMIT = 3\npytestmark = pytest.mark.skip\n"),
                         ["既存のテストにも効く `pytestmark` が足された"])
        self.assertEqual(self.found("    def test_add", "    def tearDown(self):\n        pass\n\n    def test_add"),
                         ["既存のテストにも効く `CalcTest.tearDown` が足された"])
        self.assertEqual(self.found("LIMIT = 3\n", "LIMIT = 3\nraise unittest.SkipTest('x')\n"),
                         ["関数・クラス・代入・import でない文が変わった"])

    def test_a_file_that_does_not_parse_is_found_not_ignored(self):
        self.assertEqual(ratchet.python_findings("print 'python 2'\n", PY), ["Python として読めず、既存のテストを比べられない"])


class RepositoryTest(unittest.TestCase):
    """findings() on a real repository: a clone as the runner has, with the PR commit only on the remote."""

    BEFORE = {"tests/test_calc.py": PY, "tests/data.json": "{\n}\n", "tests/calc_test.cpp": "TEST(Calc, Add) {\n}\n",
              "src/calc.py": "def add(a, b):\n    return a + b\n", "tests/old_test.py": "def test_old():\n    pass\n" * 3}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.origin, self.clone = os.path.join(temp.name, "origin"), os.path.join(temp.name, "clone")
        os.makedirs(self.origin)
        git(self.origin, "init", "-q", "-b", "main")
        self.base = self.commit(self.BEFORE)
        git(temp.name, "clone", "-q", self.origin, self.clone)
        git(self.origin, "checkout", "-q", "-b", "pr")

    def commit(self, files):
        for path, text in files.items():
            full = os.path.join(self.origin, path)
            if text is None:
                os.remove(full)
                continue
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as handle:
                handle.write(text if isinstance(text, bytes) else text.encode())
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-q", "-m", "c")
        return git(self.origin, "rev-parse", "HEAD").strip()

    def found(self, files, base=None):
        return ratchet.findings(mvi.subprocess_runner, self.clone, base or self.base, self.commit(files))

    def test_a_pr_that_only_adds_tests_or_changes_other_files_has_no_finding(self):
        self.assertEqual(self.found({"src/calc.py": "def add(a, b):\n    return b + a\n", "tests/test_new.py": PY,
                                     "tests/test_calc.py": PY + "\n    def test_mul(self):\n        pass\n",
                                     "tests/calc_test.cpp": "TEST(Calc, Add) {\n}\nTEST(Calc, Sub) {\n}\n"}), [])

    def test_deleted_and_changed_tests_are_listed_with_their_file(self):
        self.assertEqual(self.found({"tests/old_test.py": None, "tests/data.json": '{\n  "a": 1\n}\n',
                                     "tests/test_calc.py": PY.replace(", 3)", ", 4)"), "tests/calc_test.cpp": "TEST(Calc, Add) {}\n"}),
                         ["`tests/calc_test.cpp`：既存の行が 2 行、消えたか変わった", "`tests/data.json`：テストのデータか設定が変わった",
                          "`tests/old_test.py`：ファイルごと削除された", "`tests/test_calc.py`：テスト `CalcTest.test_add` が変わった"])

    def test_a_test_switched_off_by_an_added_line_in_another_language(self):
        (line,) = self.found({"tests/calc_test.cpp": "TEST(Calc, Add) {\n  GTEST_SKIP();\n}\n"})
        self.assertEqual(line, "`tests/calc_test.cpp`：テストを止める行が足された（GTEST_SKIP();）")

    def test_a_rename_is_found_and_says_when_it_is_no_test_file_any_more(self):
        old = self.BEFORE["tests/old_test.py"]
        self.assertEqual(self.found({"tests/old_test.py": None, "src/old.py": old}),
                         ["`tests/old_test.py`：`src/old.py` に名前が変わり、テストのファイルでなくなった"])
        git(self.origin, "reset", "-q", "--hard", self.base)
        self.assertEqual(self.found({"tests/old_test.py": None, "tests/new_test.py": old}),
                         ["`tests/old_test.py`：`tests/new_test.py` に名前が変わった"])

    def test_a_file_that_is_not_utf_8_is_a_finding(self):
        self.assertEqual(self.found({"tests/test_calc.py": b"x = '\xff'\n"}), ["`tests/test_calc.py`：UTF-8 で読めず、比べられない"])

    def test_test_changes_that_came_from_the_base_are_not_of_the_pr(self):
        """After the PR branched, main changed a test: compared with the merge base, not with the tip of main."""
        head = self.commit({"src/calc.py": "x = 1\n"})
        git(self.origin, "checkout", "-q", "main")
        tip = self.commit({"tests/test_calc.py": PY.replace(", 3)", ", 4)"), "tests/old_test.py": None})
        self.assertEqual(ratchet.findings(mvi.subprocess_runner, self.clone, tip, head), [])

    def test_a_git_failure_is_an_error_not_an_empty_list(self):
        with self.assertRaises(mvi.CommandError):
            ratchet.findings(mvi.subprocess_runner, self.clone, self.base, "0" * 40)


class MergeOnceTest(MergeBase):
    def with_changes(self, listed, **more):
        runner = self.runner(**more)
        runner.outputs = dict({"--name-status": listed}, **runner.outputs)
        return runner

    def test_a_deleted_test_asks_a_human_once_with_state_6_and_without_the_judge(self):
        listed = "D\0tests/test_a.py\0M\0docs/a.md\0"
        runner = self.with_changes(listed)
        self.assertEqual(self.once(runner), 0)
        self.assertEqual((self.judged(runner), self.merges(runner), len(self.writes(runner))), ([], [], 1))
        (body,) = self.posted(runner)
        self.assertTrue(body.startswith(merge.ASK_PREFIX))
        for text in ("- head: `%s`" % HEAD, "状態（ADR-0016 D4 の番号）: 6", "既存のテストを消したか変えている（1 件）",
                     "runner（判断役は呼んでいない）", "- `tests/test_a.py`：ファイルごと削除された"):
            self.assertIn(text, body)
        again = self.with_changes(listed, comments=[TEST_REPORT, review(), body])
        self.assertEqual(self.once(again), 0)
        self.assertEqual((self.judged(again), self.merges(again), self.writes(again)), ([], [], []))

    def test_without_a_changed_test_the_pr_is_judged_as_before(self):
        runner = self.with_changes("A\0tests/test_a.py\0M\0docs/a.md\0")
        self.assertEqual(self.once(runner), 0)
        self.assertEqual((len(self.judged(runner)), len(self.merges(runner))), (1, 1))

    def test_a_pr_that_could_not_be_compared_is_neither_judged_nor_merged(self):
        runner = self.runner()
        runner.fail = {"--name-status": "fatal: bad object"}
        self.assertEqual(self.once(runner), 1)
        self.assertEqual((self.judged(runner), self.merges(runner), self.writes(runner)), ([], [], []))
        self.assertTrue(any("PR #90 failed" in line for line in self.logs))

    def test_the_comment_lists_a_limited_number_and_counts_the_rest(self):
        text = ratchet.ask_details(["`t%d`：x" % n for n in range(ratchet.SHOWN + 3)])
        self.assertEqual(text.count("：x"), ratchet.SHOWN)
        self.assertTrue(text.endswith("\n- ほか 3 件"))


class ReadmeTest(unittest.TestCase):
    def test_the_readme_describes_the_check(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "README.md"), encoding="utf-8") as handle:
            text = handle.read()
        section = text.split("\n## `merge-once` の動作", 1)[1].split("\n## ", 1)[0]
        for word in ("既存のテスト", "kagari_mvi_ratchet.py", "ADR-0018", "テストを足すだけ", "merge base"):
            self.assertIn(word, section)


if __name__ == "__main__":
    unittest.main()
