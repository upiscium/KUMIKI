"""Tests for the existing-test check of `merge-once` (ADR-0018): what counts as a deleted or changed test,
against real git repositories, and what is shown of each. test_kagari_mvi_basis.py: what merge-once does with them."""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_merge as merge  # noqa: E402
import kagari_mvi_ratchet as ratchet  # noqa: E402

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


def texts(found):
    return [finding.text for finding in found]


def python_findings(before, after):
    return texts(ratchet.python_findings(before, after))


def text_findings(patch):
    return texts(ratchet.text_findings(patch))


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
        return python_findings(source, source.replace(old, new, 1))

    def test_additions_comments_docstrings_and_layout_are_no_change(self):
        more = "\n    def test_mul(self):\n        self.assertEqual(mul(2, 2), 4)\n\n\nclass NewTest(unittest.TestCase):\n" \
               "    def setUp(self):\n        pass\n"
        self.assertEqual(python_findings(PY, PY + more), [])
        self.assertEqual(self.found("import os\n", "import os\nimport sys\nfrom real import dump\n"), [])
        self.assertEqual(self.found("from real import load", "from real import (load,\n                  dump)"), [])
        self.assertEqual(self.found("  # exact", "  # really exact"), [])
        self.assertEqual(self.found('"""Adds."""', '"""Adds two numbers."""'), [])

    def test_a_deleted_a_loosened_and_a_skipped_test_are_found(self):
        self.assertEqual(python_findings(PY, PY.split("    def test_sub")[0]), ["テスト `CalcTest.test_sub` が無くなった"])
        changed = ["テスト `CalcTest.test_add` が変わった"]
        self.assertEqual(self.found("assertEqual(add(1, 2), 3)", "assertTrue(add(1, 2))"), changed)
        self.assertEqual(self.found("    def test_add", "    @unittest.skip('later')\n    def test_add"), changed)
        self.assertEqual(self.found('"""Adds."""\n', '"""Adds."""\n        return\n'), changed)
        self.assertEqual(self.found("test_add", "check_add"), ["テスト `CalcTest.test_add` が無くなった"])
        self.assertEqual(python_findings(PY, PY + "\n    def test_add(self):\n        pass\n"), changed)  # it is replaced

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
                self.assertEqual(python_findings(PY, PY.replace("LIMIT = 3\n", "LIMIT = 3\n%s = None\n" % name)),
                                 ["既存のテストにも効く `%s` が足された" % name])
        for name in ("asyncSetUp", "setUpClass", "assertEqual", "run"):
            with self.subTest(method=name):
                self.assertEqual(self.found("    def test_sub", "    async def %s(self):\n        pass\n\n    def test_sub" % name),
                                 ["既存のテストにも効く `CalcTest.%s` が足された" % name])
        fixture = "@pytest.fixture(autouse=True)\ndef no_net(monkeypatch):\n    pass\n"
        self.assertEqual(python_findings(PY, PY + fixture), ["既存のテストにも効く `no_net` が足された"])
        self.assertEqual(python_findings(PY, PY + fixture.replace("(autouse=True)", "")), [])

    def test_a_new_definition_over_a_name_the_tests_use_is_found(self):
        over = ["既存の名前 `load` を上書きするものが足された"]
        self.assertEqual(python_findings(PY, PY + "\ndef load():\n    return 3\n"), over)
        self.assertEqual(self.found("LIMIT = 3\n", "LIMIT = 3\nload = lambda: 3\n"), over)
        self.assertEqual(python_findings(PY, PY.replace(
            "LIMIT = 3\n", "LIMIT = 3\nfrom fake import *\n")), ["既存の名前を上書きしうる `from fake import *` が足された"])
        local = PY.replace("from real import load", "def load():\n    return 1")
        self.assertEqual(python_findings(local, "from fake import load\n" + local), over)

    def test_a_new_definition_over_a_builtin_or_a_star_imported_name_is_found(self):
        source = "from h import *\n\ndef test_a():\n    ok = 1\n    check(ok)\n    assert all([ok])\n"
        for name in ("check", "all"):
            for new in ("def %s(x):\n    pass\n", "from z import %s\n", "%s = print\n"):
                self.assertEqual(python_findings(source, source + new % name), ["既存の名前 `%s` を上書きするものが足された" % name])
        self.assertEqual(python_findings(source, source + "def ok(x):\n    pass\ndef other(x):\n    pass\n"), [])

    def test_new_helpers_and_names_of_any_form_are_no_change(self):
        for new in ("def setup_repo():\n    pass\n", "CASES: list = [1]\n", "A, B = 1, 2\n", "async def helper():\n    pass\n"):
            with self.subTest(new=new):
                self.assertEqual(python_findings(PY, PY.replace("LIMIT = 3\n", "LIMIT = 3\n" + new)), [])
        self.assertEqual(python_findings("\ufeff" + PY, "\ufeff" + PY + "\nX = 1\n"), [])
        self.assertEqual(python_findings("A, B = 1, 2\nasync def f():\n    pass\n", "A, B = 1, 3\nasync def f():\n    return\n"),
                         ["テストの部品 `A` が変わった", "テストの部品 `B` が変わった", "テストの部品 `f` が変わった"])

    def test_a_file_that_does_not_parse_is_found_not_ignored(self):
        self.assertEqual(python_findings("print 'python 2'\n", PY), ["Python として読めず、既存のテストを比べられない"])


class OtherLanguageTest(unittest.TestCase):
    PATCH = "diff --git a/t b/t\n--- a/t\n+++ b/t\n@@ -1,0 +2 @@ int main() {\n%s\n"

    def test_an_added_line_that_switches_a_test_off(self):
        for line in ("it.skip('a', f)", "test.only('a', f)", "describe.skipIf(ci)('a', f)", "test.concurrent.skip('a')", "xit('a', f)",
                     "fdescribe('a', f)", "    this.skip();", "TEST(Calc, DISABLED_Add) {", "GTEST_SKIP();", "#if 0", "#[ignore]",
                     "t.Skip()", "\tt.Skipf(\"x\")", "//go:build ignore", "@Disabled", "@Ignore(\"x\")", "[Ignore]", "[Skip(\"x\")]",
                     "throw XCTSkip()", "    SKIP(\"x\")", "  skip 'flaky'"):
            with self.subTest(line=line):
                self.assertEqual(text_findings(self.PATCH % ("+" + line)),
                                 ["テストを止める行が足された（%s）" % ratchet.span(line)])

    def test_other_added_lines_are_no_change(self):
        for line in ("it('skips blanks', f)", "exit(1)", "fit_model(x)", "#if 01", "arr[Skipped]", "skipped = 1", "submit('a')"):
            with self.subTest(line=line):
                self.assertEqual(text_findings(self.PATCH % ("+" + line)), [])

    def test_a_line_that_only_moved_to_the_end_is_found(self):
        moved = "-  EXPECT_EQ(a, 1);\n+  EXPECT_EQ(a, 1);"
        self.assertEqual(text_findings(self.PATCH % moved), ["既存の行が 1 行、消えたか変わった"])

    def test_a_line_break_at_the_end_is_no_change_of_the_last_line(self):
        ended = "-}\n\\ No newline at end of file\n+}\n+TEST(A, B) {}"
        self.assertEqual(text_findings(self.PATCH % ended), [])
        self.assertEqual(text_findings(self.PATCH % ended.replace("+}\n", "+;\n")), ["既存の行が 1 行、消えたか変わった"])

    def test_text_of_the_pr_stays_in_one_code_span(self):
        self.assertEqual(ratchet.span(" @Disabled `x`\n# y"), "`@Disabled 'x' # y`")


class RepositoryBase(unittest.TestCase):
    """A real repository: a clone as the runner has, with the PR commit only on the remote."""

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
        return texts(self.findings(files, base))

    def findings(self, files, base=None):
        return ratchet.findings(mvi.subprocess_runner, self.clone, base or self.base, self.commit(files))


class RepositoryTest(RepositoryBase):
    """findings() on a real repository."""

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


class DetailTest(RepositoryBase):
    """What the session that looks for a basis gets to see of each finding."""

    def test_a_changed_test_shows_both_sides_whole_and_nothing_else(self):
        (item,) = ratchet.python_findings(PY, PY.replace("assertEqual(add(1, 2), 3)  # exact", "assertTrue(add(1, 2))"))
        self.assertEqual(item.detail, "     def test_add(self):\n         \"\"\"Adds.\"\"\"\n"
                                      "-        self.assertEqual(add(1, 2), 3)  # exact\n+        self.assertTrue(add(1, 2))")

    def test_a_decorator_a_deleted_test_a_class_head_and_an_added_part_are_shown(self):
        for old, new, wanted in (("    def test_sub", "    @unittest.skip('x')\n    def test_sub", "+    @unittest.skip('x')"),
                                 ("    def test_sub(self):\n        self.assertEqual(sub(3, 2), 1)\n", "", "-    def test_sub(self):"),
                                 ("CalcTest(unittest.TestCase)", "CalcTest(object)", "+class CalcTest(object):"),
                                 ("    def test_sub", "    def tearDown(self):\n        stop()\n\n    def test_sub", "+        stop()"),
                                 ("LIMIT = 3\n", "LIMIT = 3\nraise SystemExit\n", "+raise SystemExit")):
            with self.subTest(new=new):
                (item,) = ratchet.python_findings(PY, PY.replace(old, new, 1))
                self.assertIn(wanted, item.detail.split("\n"))

    def test_other_files_show_their_diff_and_a_deleted_one_its_tests_or_its_start(self):
        found = {item.text: item.detail for item in self.findings({
            "tests/test_calc.py": None, "tests/data.json": '{\n  "a": 1\n}\n', "tests/calc_test.cpp": None})}
        self.assertIn('+  "a": 1', found["`tests/data.json`：テストのデータか設定が変わった"].split("\n"))
        self.assertEqual(found["`tests/test_calc.py`：ファイルごと削除された"],
                         "その中のテスト: CalcTest, CalcTest.test_add, CalcTest.test_sub")
        self.assertEqual(found["`tests/calc_test.cpp`：ファイルごと削除された"], "中身:\nTEST(Calc, Add) {\n}")

    def test_of_a_deleted_file_every_test_is_named_and_lines_left_out_are_counted(self):
        text = "".join("def test_%d():\n    pass\n" % n for n in range(99))
        self.assertTrue(ratchet.deleted(text).endswith("test_97, test_98"))
        self.assertTrue(ratchet.deleted("expect(1)\n" * (ratchet.DELETED_LINES + 2)).endswith("expect(1)\n（ほか 2 行）"))

    def test_with_something_gone_what_was_added_to_the_file_is_shown(self):
        """A test that was renamed and loosened reads as a deletion only, unless the new one is shown too."""
        source = PY.replace("def test_add", "def test_add_numbers").replace("assertEqual(add(1, 2), 3)", "assertTrue(add(1, 2))")
        (item,) = ratchet.python_findings(PY, source)
        self.assertEqual(item.text, "テスト `CalcTest.test_add` が無くなった")
        self.assertIn("+        self.assertTrue(add(1, 2))  # exact", item.added.split("\n"))
        self.assertNotIn("test_sub", item.added)
        (item,) = ratchet.python_findings(PY, PY.replace(", 3)", ", 4)") + "\n    def test_new(self):\n        pass\n")
        self.assertEqual(item.added, "")  # nothing is gone

    def test_added_methods_stand_under_their_own_class(self):
        more = "\n\nclass B(Base):\n    def test_x(self):\n        weak()\n\n\nclass C(Base):\n    def test_x(self):\n        strong()\n"
        (item,) = ratchet.python_findings(PY, PY.split("    def test_sub")[0].rstrip() + more)
        self.assertEqual([line[1:].strip() for line in item.added.split("\n")],
                         ["class B(Base):", "def test_x(self):", "weak()", "class C(Base):", "def test_x(self):", "strong()"])

    def test_a_renamed_data_file_with_another_content_shows_its_diff(self):
        rows = "".join('{"n": %d}\n' % n for n in range(20))
        base = self.commit({"tests/golden.jsonl": rows})
        moved = self.findings({"tests/golden.jsonl": None, "tests/cases.jsonl": rows}, base)
        self.assertEqual(texts(moved), ["`tests/golden.jsonl`：`tests/cases.jsonl` に名前が変わった"])
        git(self.origin, "reset", "-q", "--hard", base)
        renamed, changed = self.findings({"tests/golden.jsonl": None, "tests/cases.jsonl": rows.replace("7}", "null}", 1)}, base)
        self.assertEqual(changed.text, "`tests/golden.jsonl`：テストのデータか設定が変わった")
        self.assertIn('+{"n": null}', changed.detail.split("\n"))

    def test_what_cannot_be_shown_says_so(self):
        for item in self.findings({"tests/data.json": b"\0\1", "tests/calc_test.cpp": b"\0\2", "tests/test_calc.py": b"x = '\xff'\n"}):
            self.assertIsNone(item.detail, item.text)
        base = self.commit({"tests/a.png": b"\xff\0"})
        (item,) = self.findings({"tests/a.png": None}, base)
        self.assertEqual((item.text, item.detail), ("`tests/a.png`：ファイルごと削除された", None))

    def test_an_import_shows_only_its_own_name(self):
        old, new = "from real import (%s)\n", "from fake import (%s)\n"
        names = ", ".join("n%d as m%d" % (n, n) for n in range(3))
        found = ratchet.python_findings(old % names, new % names)
        self.assertEqual(found[1].detail, "-from real import n1 as m1\n+from fake import n1 as m1")
        (item,) = ratchet.python_findings("import a.b as c\n", "import d.b as c\n")
        self.assertEqual(item.detail, "-import a.b as c\n+import d.b as c")


class ReadmeTest(unittest.TestCase):
    def test_the_readme_describes_the_check(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "README.md"), encoding="utf-8") as handle:
            text = handle.read()
        section = text.split("\n## `merge-once` の動作", 1)[1].split("\n## ", 1)[0]
        for word in ("既存のテスト", "kagari_mvi_ratchet.py", "kagari_mvi_basis.py", "ADR-0018", "根拠", "テストを足すだけ", "merge base"):
            self.assertIn(word, section)


if __name__ == "__main__":
    unittest.main()
