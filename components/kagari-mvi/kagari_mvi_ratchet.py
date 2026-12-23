"""Existing tests that a PR deletes or changes (ADR-0018): `merge-once` asks a human about them.

The runner re-runs the Issue's test command, so a PR that deletes or loosens an existing test still passes.
This module compares the test files of the merge base with those of the PR head, in the runner's clone and
through git only: nothing of the PR is run or imported. Adding tests is no finding. It does not judge
whether a change is right; it lists what a human should look at. What it cannot compare is a finding too.
"""
from __future__ import annotations

import ast
import os
import re
import unittest
from typing import Any, Callable, Dict, List, Sequence, Tuple

from kagari_mvi_exec import SAFE_GIT

Run = Callable[..., str]
Change = Tuple[str, str, str]  # status letter, path at the merge base, path at the head
TEST_DIRS = ("test", "tests", "__tests__", "testdata", "__snapshots__")  # all below is of the tests: data too
TEST_DIR_NAME = re.compile(r"(?:^|[_.\-])(?:tests?|testing)$", re.I)  # integration_tests/, MyApp.Tests/
SPEC_DIRS = ("spec", "specs", "e2e")  # code only: a `specs/` directory often holds design documents
TEST_NAME = re.compile(r"(?:^|[_.\-])(?:tests?|specs?|testkit|testutils?|conftest)(?:[_.\-]|$)", re.I)
CAMEL_NAME = re.compile(r"(?:[a-z0-9]Tests?|[a-z0-9]Spec)$")  # FooTest.java, FooTests.cs
DOCUMENTS = (".md", ".rst", ".adoc", ".txt")
CODE = (".py", ".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".m", ".mm", ".rs", ".go", ".java", ".kt", ".scala",
        ".cs", ".swift", ".dart", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".svelte", ".vue", ".rb", ".php",
        ".ex", ".exs", ".hs", ".lua", ".zig", ".sh", ".bash", ".bats", ".nix", ".cmake", ".just")
BUILD_FILES = ("cmakelists.txt", "meson.build", "makefile", "justfile")  # a new test adds a line here
# An added line that turns off a test that is already there (languages other than Python): the usual spellings only.
SWITCHED_OFF = re.compile(
    r"\b(?:it|test|describe|context|suite)\s*\.\s*(?:concurrent\s*\.\s*)?(?:skip|skipIf|only|todo|fixme|failing)\b"
    r"|\b[xf](?:it|test|describe)\s*\(|\bthis\.skip\s*\(|\bDISABLED_\w|\bGTEST_SKIP\b|^\s*#\s*if\s+0\b|#\[\s*ignore\b"
    r"|\bt\.Skip(?:f|Now)?\s*\(|^//go:build ignore\b|@(?:Ignore|Disabled)\b|\[(?:Ignore|Skip)\b|\bXCTSkip|\bSKIP\s*\("
    r"|^\s*skip(?:\s|$)")
# Added to a module or class that was there, these act on its existing tests. unittest's own methods count too.
ACTS_ON_ALL = re.compile(r"(?:setUpModule|tearDownModule|load_tests|(?:setup|teardown)_(?:module|function|class|method)"
                         r"|pytest_\w+|pytestmark|collect_ignore(?:_glob)?|__test__)$")
WHOLE_DIRECTORY = ("conftest.py", "__init__.py")  # a new one of these acts on the tests beside it
SHOWN = 20  # findings listed in the comment


def is_test_file(path: str) -> bool:
    """By the path only: repositories do not declare where their tests are."""
    *dirs, name = path.split("/")
    stem, ext = os.path.splitext(name)
    if stem.upper() == "README":
        return False
    if any(part.lower() in TEST_DIRS for part in dirs):
        return True
    if ext.lower() in DOCUMENTS:
        return False
    if any(TEST_DIR_NAME.search(part) for part in dirs):
        return True
    if ext.lower() in CODE and any(part.lower() in SPEC_DIRS for part in dirs):
        return True
    return bool(TEST_NAME.search(stem) or CAMEL_NAME.search(stem))


def is_code(path: str) -> bool:
    """In these files a line can be added without touching what the existing tests expect."""
    return os.path.splitext(path)[1].lower() in CODE or path.rsplit("/", 1)[-1].lower() in BUILD_FILES


def span(text: str) -> str:
    """Text of the PR as one code span: no line break, no markup and no mention can come out of it."""
    return "`%s`" % " ".join(text.split())[:200].replace("`", "'")


def without_docstring(node: Any) -> str:
    """The code of a function as text: no comments, no line numbers, no docstring."""
    if ast.get_docstring(node, clean=False) is not None:
        node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(node)


def assigned(node: Any) -> List[str]:
    """The names of an assignment to plain names (`A = 1`, `A: int = 1`, `A, B = 1, 2`), else []."""
    targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
    parts = [part for t in targets for part in (t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t])]
    return [part.id for part in parts] if all(isinstance(part, ast.Name) for part in parts) else []


def autouse(body: Sequence[Any]) -> List[str]:
    """Names of pytest fixtures that every test of their scope gets without asking."""
    return [node.name for top in body for node in [top] + (top.body if isinstance(top, ast.ClassDef) else [])
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any("arg='autouse'" in ast.dump(decorator) for decorator in node.decorator_list)]


def units(body: Sequence[Any], prefix: str = "") -> Dict[str, List[str]]:
    """{name: [code, ...]} of the statements of a module or class; a name defined twice has two entries."""
    found: Dict[str, List[str]] = {}
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            items = [(node.name, without_docstring(node))]
        elif isinstance(node, ast.ClassDef):
            head = ast.dump(ast.ClassDef(name=node.name, bases=node.bases, keywords=node.keywords, body=[],
                                         decorator_list=node.decorator_list))
            items = [(node.name, head)]
            for name, codes in units(node.body, prefix + node.name + ".").items():
                found.setdefault(name, []).extend(codes)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):  # one entry per imported name: adding one is no change
            source = "%s%s" % ("." * node.level, node.module or "") if isinstance(node, ast.ImportFrom) else ""
            items = [("import " + (a.asname or a.name), "%s:%s" % (source, a.name)) for a in node.names]
        elif assigned(node):
            items = [(name, ast.dump(node)) for name in assigned(node)]
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # a docstring
        else:
            items = [("%s 行の文" % node.lineno, ast.dump(node))]
        for name, code in items:
            found.setdefault(prefix + name, []).append(code)
    return found


def is_test_name(name: str) -> bool:
    last = name.rsplit(".", 1)[-1]
    return last.startswith("test") or (not name.startswith("import ") and bool(re.match(r"Test|\w*Tests?$", last)))


def python_findings(before: str, after: str) -> List[str]:
    """What is gone, changed, or added on top of the existing tests, between two texts of one Python file."""
    try:
        trees = [ast.parse(text.lstrip("\ufeff")).body for text in (before, after)]
        fixtures = set(autouse(trees[1])) - set(autouse(trees[0]))
        old, new = [units(tree) for tree in trees]
    except (SyntaxError, ValueError, RecursionError):
        return ["Python として読めず、既存のテストを比べられない"]
    found = []
    for name, codes in old.items():
        kind = "テスト" if is_test_name(name) else "テストの部品"
        if name.endswith(" 行の文"):  # keyed by line number, so compared by its code below
            continue
        if name not in new:
            found.append("%s `%s` が無くなった" % (kind, name))
        elif new[name] != codes:
            found.append("%s `%s` が変わった" % (kind, name))
    loose = [[code for name, codes in side.items() if name.endswith(" 行の文") for code in codes] for side in (old, new)]
    if sorted(loose[0]) != sorted(loose[1]):
        found.append("関数・クラス・代入・import でない文が変わった")
    known = {name.replace("import ", "") for name in old}
    for name in new:
        scope, _, last = name.rpartition(".")
        if name in old or name.endswith(" 行の文") or (scope and scope not in old):
            continue  # not added, or in a class that is new itself
        if name.replace("import ", "") in known:  # a local `load` over an imported one, or the other way round
            found.append("既存の名前 `%s` を上書きするものが足された" % name.replace("import ", ""))
        elif ACTS_ON_ALL.match(last) or last in fixtures or (scope and hasattr(unittest.IsolatedAsyncioTestCase, last)):
            found.append("既存のテストにも効く `%s` が足された" % name)
    return found


def text_findings(patch: str) -> List[str]:
    """For a code file in another language, from its `git diff -U0`: lines that are gone, or an added line that
    turns a test off."""
    if "\nBinary files " in patch:
        return ["バイナリとして変わった"]
    _, hunk, rest = patch.partition("\n@@ ")  # without a hunk, only the mode or the name changed
    lines = (hunk + rest).split("\n")
    gone, added = ([line[1:] for line in lines if line.startswith(sign)] for sign in "-+")
    if any(line.startswith("\\ No newline") for line in lines) and gone and gone[-1] in added:
        gone.pop()  # the last line only got its line break
    if gone:
        return ["既存の行が %d 行、消えたか変わった" % len(gone)]
    off = next((line for line in added if SWITCHED_OFF.search(line)), None)
    return ["テストを止める行が足された（%s）" % span(off)] if off else []


def changes(listed: str) -> List[Change]:
    """`git diff --name-status -z -M`: a rename or copy has two paths, everything else one."""
    fields = listed.split("\0")
    found: List[Change] = []
    while len(fields) > 1:
        two = fields[0][:1] in ("R", "C")
        found.append((fields[0][:1], fields[1], fields[2] if two else fields[1]))
        fields = fields[3 if two else 2:]
    return found


def file_findings(run: Run, git: List[str], base: str, head: str, change: Change) -> List[str]:
    """Raises UnicodeDecodeError when a compared file is not UTF-8."""
    status, old, new = change
    if status in ("A", "C"):
        return python_findings("", run(git + ["show", "%s:%s" % (head, new)])) if (
            new.rsplit("/", 1)[-1] in WHOLE_DIRECTORY) else []
    if status == "D":
        return ["ファイルごと削除された"]
    if status == "T":
        return ["ファイルの種類が変わった"]
    found = [] if old == new else ["%s に名前が変わった" % span(new)] if is_test_file(new) else [
        "%s に名前が変わり、テストのファイルでなくなった" % span(new)]
    if old.lower().endswith(".py") and new.lower().endswith(".py"):
        return found + python_findings(*(run(git + ["show", "%s:%s" % side]) for side in ((base, old), (head, new))))
    if not is_code(old):  # data, a snapshot, a configuration: an added line changes what is expected too
        return found + ["テストのデータか設定が変わった"] if old == new else found
    return found + text_findings(run(git + ["diff", "--no-ext-diff", "--no-textconv", "-M", "-U0", "%s..%s" % (base, head),
                                            "--"] + sorted({old, new})))


def findings(run: Run, clone: str, base: str, head: str) -> List[str]:
    """One line per existing test (or part of one) that `head` deletes or changes, compared with the merge base.

    `base` and `head` must be in the clone already (pr_diff fetches them the same way). Raises CommandError
    when git fails, so a PR that could not be compared is never treated as one without findings."""
    git = ["git", "--literal-pathspecs", "-C", clone] + SAFE_GIT
    for sha in (base, head):
        run(git + ["fetch", "--no-tags", "origin", sha])
    start = run(git + ["merge-base", base, head]).strip()
    listed = run(git + ["diff", "--no-ext-diff", "--name-status", "-z", "-M", "%s..%s" % (start, head)])
    found = []
    for change in changes(listed):
        if is_test_file(change[1]):
            try:
                what = file_findings(run, git, start, head, change)
            except UnicodeDecodeError:
                what = ["UTF-8 で読めず、比べられない"]
            found += ["%s：%s" % (span(change[1]), text) for text in what]
    return found


def ask_reason(found: Sequence[str]) -> str:
    return "既存のテストを消したか変えている（%d 件）。テストが通っても、前と同じことを保証しているとは限らない" % len(found)


def ask_details(found: Sequence[str]) -> str:
    """The list for the comment, after the fixed lines of ask_body."""
    more = ["- ほか %d 件" % (len(found) - SHOWN)] if len(found) > SHOWN else []
    return "\n\n消したか変えた既存のテスト：\n" + "\n".join(["- " + line for line in found[:SHOWN]] + more)
