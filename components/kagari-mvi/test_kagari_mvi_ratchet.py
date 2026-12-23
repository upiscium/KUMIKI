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
                     "a.spec.js", "src/FooTest.java", "conftest.py", "kagari_mvi_testkit.py", "spec/a_helper.rb", "Tests/A.swift",
                     "pkg/testdata/golden.json", "src/__snapshots__/App.snap", "integration_tests/calc.py", "MyApp.Tests/Calc.cs"):
            self.assertTrue(ratchet.is_test_file(path), path)
        for path in ("src/latest.py", "src/contest.py", "docs/test-plan.md", "docs/specs/api.md", "docs/specs/api.json",
                     "tests/README.md", "docs/testing/plan.md",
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

    def test_each_name_that_acts_on_the_existing_tests(self):
        for name in ("setUpModule", "tearDownModule", "load_tests", "setup_module", "teardown_function", "pytest_collection_modifyitems",
                     "collect_ignore", "collect_ignore_glob", "__test__"):
            with self.subTest(name=name):
                self.assertEqual(ratchet.python_findings(PY, PY.replace("LIMIT = 3\n", "LIMIT = 3\n%s = None\n" % name)),
                                 ["既存のテストにも効く `%s` が足された" % name])
        for name in ("asyncSetUp", "setUpClass", "assertEqual", "run"):
            with self.subTest(method=name):
                self.assertEqual(self.found("    def test_sub", "    async def %s(self):\n        pass\n\n    def test_sub" % name),
                                 ["既存のテストにも効く `CalcTest.%s` が足された" % name])
        fixture = "@pytest.fixture(autouse=True)\ndef no_net(monkeypatch):\n    pass\n"
        self.assertEqual(ratchet.python_findings(PY, PY + fixture), ["既存のテストにも効く `no_net` が足された"])
        self.assertEqual(ratchet.python_findings(PY, PY + fixture.replace("(autouse=True)", "")), [])

    def test_a_new_definition_over_a_name_the_tests_use_is_found(self):
        over = ["既存の名前 `load` を上書きするものが足された"]
        self.assertEqual(ratchet.python_findings(PY, PY + "\ndef load():\n    return 3\n"), over)
        self.assertEqual(self.found("LIMIT = 3\n", "LIMIT = 3\nload = lambda: 3\n"), over)
        local = PY.replace("from real import load", "def load():\n    return 1")
        self.assertEqual(ratchet.python_findings(local, "from fake import load\n" + local), over)

    def test_new_helpers_and_names_of_any_form_are_no_change(self):
        for new in ("def setup_repo():\n    pass\n", "CASES: list = [1]\n", "A, B = 1, 2\n", "async def helper():\n    pass\n"):
            with self.subTest(new=new):
                self.assertEqual(ratchet.python_findings(PY, PY.replace("LIMIT = 3\n", "LIMIT = 3\n" + new)), [])
        self.assertEqual(ratchet.python_findings("\ufeff" + PY, "\ufeff" + PY + "\nX = 1\n"), [])
        self.assertEqual(ratchet.python_findings("A, B = 1, 2\nasync def f():\n    pass\n", "A, B = 1, 3\nasync def f():\n    return\n"),
                         ["テストの部品 `A` が変わった", "テストの部品 `B` が変わった", "テストの部品 `f` が変わった"])

    def test_a_file_that_does_not_parse_is_found_not_ignored(self):
        self.assertEqual(ratchet.python_findings("print 'python 2'\n", PY), ["Python として読めず、既存のテストを比べられない"])


class OtherLanguageTest(unittest.TestCase):
    PATCH = "diff --git a/t b/t\n--- a/t\n+++ b/t\n@@ -1,0 +2 @@ int main() {\n%s\n"

    def test_an_added_line_that_switches_a_test_off(self):
        for line in ("it.skip('a', f)", "test.only('a', f)", "describe.skipIf(ci)('a', f)", "test.concurrent.skip('a')", "xit('a', f)",
                     "fdescribe('a', f)", "    this.skip();", "TEST(Calc, DISABLED_Add) {", "GTEST_SKIP();", "#if 0", "#[ignore]",
                     "t.Skip()", "\tt.Skipf(\"x\")", "//go:build ignore", "@Disabled", "@Ignore(\"x\")", "[Ignore]", "[Skip(\"x\")]",
                     "throw XCTSkip()", "    SKIP(\"x\")", "  skip 'flaky'"):
            with self.subTest(line=line):
                self.assertEqual(ratchet.text_findings(self.PATCH % ("+" + line)),
                                 ["テストを止める行が足された（%s）" % ratchet.span(line)])

    def test_other_added_lines_are_no_change(self):
        for line in ("it('skips blanks', f)", "exit(1)", "fit_model(x)", "#if 01", "arr[Skipped]", "skipped = 1", "submit('a')"):
            with self.subTest(line=line):
                self.assertEqual(ratchet.text_findings(self.PATCH % ("+" + line)), [])

    def test_a_line_break_at_the_end_is_no_change_of_the_last_line(self):
        ended = "-}\n\\ No newline at end of file\n+}\n+TEST(A, B) {}"
        self.assertEqual(ratchet.text_findings(self.PATCH % ended), [])
        self.assertEqual(ratchet.text_findings(self.PATCH % ended.replace("+}\n", "+;\n")), ["既存の行が 1 行、消えたか変わった"])

    def test_text_of_the_pr_stays_in_one_code_span(self):
        self.assertEqual(ratchet.span(" @Disabled `x`\n# y"), "`@Disabled 'x' # y`")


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
        self.assertEqual(line, "`tests/calc_test.cpp`：テストを止める行が足された（`GTEST_SKIP();`）")

    def test_a_rename_is_found_and_says_when_it_is_no_test_file_any_more(self):
        old = self.BEFORE["tests/old_test.py"]
        self.assertEqual(self.found({"tests/old_test.py": None, "src/old.py": old}),
                         ["`tests/old_test.py`：`src/old.py` に名前が変わり、テストのファイルでなくなった"])
        git(self.origin, "reset", "-q", "--hard", self.base)
        self.assertEqual(self.found({"tests/old_test.py": None, "tests/new_test.py": old}),
                         ["`tests/old_test.py`：`tests/new_test.py` に名前が変わった"])

    def test_a_renamed_file_is_still_compared(self):
        self.assertEqual(self.found({"tests/test_calc.py": None, "tests/test_calc2.py": PY.replace(", 3)", ", 4)")}),
                         ["`tests/test_calc.py`：`tests/test_calc2.py` に名前が変わった", "`tests/test_calc.py`：テスト `CalcTest.test_add` が変わった"])

    def test_a_new_conftest_acts_on_the_tests_beside_it_and_a_plain_one_does_not(self):
        self.assertEqual(self.found({"tests/conftest.py": "import pytest\nCASES = [1]\n"}), [])
        self.assertEqual(self.found({"tests/sub/conftest.py": "collect_ignore = ['test_a.py']\n"}),
                         ["`tests/sub/conftest.py`：既存のテストにも効く `collect_ignore` が足された"])

    def test_a_new_test_in_the_build_file_is_no_change(self):
        base = self.commit({"tests/CMakeLists.txt": "add_test(a a)\n"})
        self.assertEqual(self.found({"tests/CMakeLists.txt": "add_test(a a)\nadd_test(b b)\n"}, base), [])
        (line,) = self.found({"tests/CMakeLists.txt": "add_test(b b)\n"}, base)
        self.assertIn("既存の行が 1 行、消えたか変わった", line)

    def test_a_path_that_looks_like_a_pattern_is_compared_as_itself(self):
        base = self.commit({"p/[Slug].test.ts": "expect(1)\n", "p/S.test.ts": "expect(1)\n"})
        self.assertEqual(self.found({"p/[Slug].test.ts": "expect(2)\n", "p/S.test.ts": "expect(1)\nexpect(3)\n"}, base),
                         ["`p/[Slug].test.ts`：既存の行が 1 行、消えたか変わった"])

    def test_a_test_file_replaced_by_a_link_and_a_binary_one_are_found(self):
        os.remove(os.path.join(self.origin, "tests/calc_test.cpp"))
        os.symlink("../src/calc.py", os.path.join(self.origin, "tests/calc_test.cpp"))
        self.assertEqual(self.found({}), ["`tests/calc_test.cpp`：ファイルの種類が変わった"])
        git(self.origin, "reset", "-q", "--hard", self.base)
        self.assertEqual(self.found({"tests/calc_test.cpp": b"\0\1"}), ["`tests/calc_test.cpp`：バイナリとして変わった"])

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
