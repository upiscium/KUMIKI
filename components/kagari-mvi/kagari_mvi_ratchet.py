"""Existing tests that a PR deletes or changes (ADR-0018): `merge-once` lets them pass only with a basis in the Issue.

The runner re-runs the Issue's test command, so a PR that deletes or loosens an existing test still passes.
This module compares the test files of the merge base with those of the PR head, in the runner's clone and
through git only: nothing of the PR is run or imported. Adding tests is no finding. It does not judge
whether a change is right; kagari_mvi_basis.py looks for the basis. What it cannot compare is a finding too.
"""
from __future__ import annotations

import ast
import difflib
import os
import re
import unittest
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from kagari_mvi_exec import SAFE_GIT, CommandError

Run = Callable[..., str]
Change = Tuple[str, str, str]  # status letter, path at the merge base, path at the head
Added = Tuple[str, str]  # path, and what the PR added to it
Unit = Tuple[str, str]  # one statement: its code without comments, layout and docstring, and its source as written


class Finding(NamedTuple):
    """One existing test, or part of one, that the PR deletes or changes."""
    text: str  # for the comment
    detail: Optional[str]  # what changed, for the session that looks for a basis; None: it cannot be shown
    short: str = ""  # of a deleted Python file: only the names of its tests, for when the details are too long together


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
GIT = ["git", "--literal-pathspecs"]
WHOLE_DIRECTORY = ("conftest.py", "__init__.py")  # a new one of these acts on the tests beside it
UNSHOWN = "(it cannot be shown)"
UNPARSED = (SyntaxError, ValueError, RecursionError, MemoryError)  # of ast.parse; the last for a very deep or long line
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


def written(lines: Sequence[str], node: Any) -> str:
    """The source of a statement with its decorators; of a class only what stands before its body."""
    first = min([node.lineno] + [decorator.lineno for decorator in getattr(node, "decorator_list", [])])
    last = max(node.body[0].lineno - 1, node.lineno) if isinstance(node, ast.ClassDef) else node.end_lineno
    return "\n".join(lines[first - 1:last])


def units(body: Sequence[Any], lines: Sequence[str], prefix: str = "") -> Dict[str, List[Unit]]:
    """{name: [unit, ...]} of the statements of a module or class; a name defined twice has two entries."""
    found: Dict[str, List[Unit]] = {}
    for node in body:
        source = written(lines, node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            items = [(node.name, without_docstring(node))]
        elif isinstance(node, ast.ClassDef):
            head = ast.dump(ast.ClassDef(name=node.name, bases=node.bases, keywords=node.keywords, body=[],
                                         decorator_list=node.decorator_list))
            items = [(node.name, head)]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):  # one entry per imported name: adding one is no change
            origin = "%s%s" % ("." * node.level, node.module or "") if isinstance(node, ast.ImportFrom) else ""
            items = [("import " + (a.asname or a.name), "%s:%s" % (origin, a.name)) for a in node.names]
        elif assigned(node):
            items = [(name, ast.dump(node)) for name in assigned(node)]
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # a docstring
        else:
            items = [("%s 行の文" % node.lineno, ast.dump(node))]
        for name, code in items:
            if name.startswith("import ") and isinstance(node, (ast.Import, ast.ImportFrom)):
                origin, _, what = code.rpartition(":")  # only this name, not the whole list it stands in
                short = "import " + what + ("" if name == "import " + what else " as " + name[len("import "):])
                source = "from %s %s" % (origin, short) if origin else short
            found.setdefault(prefix + name, []).append((code, source))
        if isinstance(node, ast.ClassDef):  # after its first line, so that the methods read as those of this class
            for name, inner in units(node.body, lines, prefix + node.name + ".").items():
                found.setdefault(name, []).extend(inner)
    return found


def names_from_outside(body: Sequence[Any]) -> set:
    """Names the module uses but never binds: builtins, and what a star import brings in."""
    nodes = [node for top in body for node in ast.walk(top)]
    used = {node.id for node in nodes if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)}
    return used - {node.id for node in nodes if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
                   } - {node.arg for node in nodes if isinstance(node, ast.arg)}


def compared(old: Sequence[Unit], new: Sequence[Unit]) -> str:
    """The whole of both sides as one diff, without its header."""
    sides = ["\n".join(source for _, source in side).split("\n") if side else [] for side in (old, new)]
    diff = list(difflib.unified_diff(*sides, lineterm="", n=len(sides[0]) + len(sides[1])))
    return "\n".join(diff[3:])  # one hunk: after `---`, `+++` and `@@`


def is_test_name(name: str) -> bool:
    last = name.rsplit(".", 1)[-1]
    return last.startswith("test") or (not name.startswith("import ") and bool(re.match(r"Test|\w*Tests?$", last)))


def python_findings(before: str, after: str) -> List[Finding]:
    """What is gone, changed, or added on top of the existing tests, between two texts of one Python file."""
    try:
        texts = [text.lstrip("\ufeff") for text in (before, after)]
        trees = [ast.parse(text).body for text in texts]
        fixtures = set(autouse(trees[1])) - set(autouse(trees[0]))
        old, new = [units(tree, text.split("\n")) for tree, text in zip(trees, texts)]
    except UNPARSED:
        return [Finding("Python として読めず、既存のテストを比べられない", None)]
    found = []
    loose: List[List[Unit]] = [[unit for name, items in side.items() if name.endswith(" 行の文") for unit in items]
                               for side in (old, new)]
    for name, items in old.items():
        kind = "テスト" if is_test_name(name) else "テストの部品"
        if name.endswith(" 行の文"):  # keyed by line number, so compared by its code below
            continue
        if name not in new:
            found.append(Finding("%s `%s` が無くなった" % (kind, name), compared(items, [])))
        elif [code for code, _ in new[name]] != [code for code, _ in items]:
            found.append(Finding("%s `%s` が変わった" % (kind, name), compared(items, new[name])))
    if sorted(code for code, _ in loose[0]) != sorted(code for code, _ in loose[1]):
        found.append(Finding("関数・クラス・代入・import でない文が変わった", compared(*loose)))
    known = {name.replace("import ", "") for name in old} | names_from_outside(trees[0])
    for name, items in new.items():
        scope, _, last = name.rpartition(".")
        if name in old or name.endswith(" 行の文") or (scope and scope not in old):
            continue  # not added, or in a class that is new itself
        if last == "import *":  # it can replace any name the tests use
            found.append(Finding("既存の名前を上書きしうる `%s` が足された" % items[0][1], compared([], items)))
        elif name.replace("import ", "") in known:  # a local `load` over an imported one, or the other way round
            found.append(Finding("既存の名前 `%s` を上書きするものが足された" % name.replace("import ", ""),
                                 compared([], items)))
        elif ACTS_ON_ALL.match(last) or last in fixtures or (scope and hasattr(unittest.IsolatedAsyncioTestCase, last)):
            found.append(Finding("既存のテストにも効く `%s` が足された" % name, compared([], items)))
    return found


def python_additions(before: str, after: str) -> str:
    """The functions, classes, assignments and imports that only the later of two texts of one Python file has."""
    texts = [text.lstrip("\ufeff") for text in (before, after)]
    try:
        old, new = [units(ast.parse(text).body, text.split("\n")) for text in texts]
    except UNPARSED:
        return ""  # python_findings says that this file cannot be compared
    parts: List[str] = []
    for name, items in new.items():
        if name in old or name.endswith(" 行の文"):
            continue
        scope = name.rpartition(".")[0]
        for _, source in items:
            shown = ("# in the class %s, which was there:\n" % scope if scope in old else "") + source
            if shown not in parts[-1:]:  # `A, B = 1, 2` has two names
                parts.append(shown)
    return "\n".join(parts)


def text_findings(patch: str) -> List[Finding]:
    """For a code file in another language, from its `git diff -U0`: lines that are gone, or an added line that
    turns a test off."""
    if "\nBinary files " in patch:
        return [Finding("バイナリとして変わった", None)]
    _, hunk, rest = patch.partition("\n@@ ")  # without a hunk, only the mode or the name changed
    lines = (hunk + rest).split("\n")
    gone, added = ([line[1:] for line in lines if line.startswith(sign)] for sign in "-+")
    if any(line.startswith("\\ No newline") for line in lines) and gone and gone[-1] in added:
        gone.pop()  # the last line only got its line break
    if gone:
        return [Finding("既存の行が %d 行、消えたか変わった" % len(gone), "@@ " + rest)]
    off = next((line for line in added if SWITCHED_OFF.search(line)), None)
    return [Finding("テストを止める行が足された（%s）" % span(off), "@@ " + rest)] if off else []


def changes(names: str) -> List[Change]:
    """`git diff --name-status -z -M`: a rename or copy has two paths, everything else one."""
    fields = names.split("\0")
    found: List[Change] = []
    while len(fields) > 1:
        two = fields[0][:1] in ("R", "C")
        found.append((fields[0][:1], fields[1], fields[2] if two else fields[1]))
        fields = fields[3 if two else 2:]
    return found


def deleted(text: str) -> Tuple[str, str]:
    """(all of a deleted file, the names of its Python tests or "")."""
    text = text.lstrip("\ufeff").rstrip("\n")
    try:
        names = [name for name in units(ast.parse(text).body, text.split("\n")) if is_test_name(name)]
    except UNPARSED:
        names = []
    return "中身:\n" + text, "長いので、中のテストの名前だけ（only the names）: %s" % ", ".join(names) if names else ""


def file_findings(run: Run, git: List[str], base: str, head: str, change: Change) -> List[Finding]:
    status, old, new = change

    def text(commit: str, path: str) -> str:
        return run(git + ["show", "%s:%s" % (commit, path)])
    if status == "A":
        return python_findings("", text(head, new)) if new.rsplit("/", 1)[-1] in WHOLE_DIRECTORY else []
    if status == "D":
        try:
            return [Finding("ファイルごと削除された", *deleted(text(base, old)))]
        except (UnicodeDecodeError, CommandError):  # not text, or no file at all (a submodule)
            return [Finding("ファイルごと削除された", None)]
    if status == "T":
        return [Finding("ファイルの種類が変わった", None)]
    try:
        found = [] if old == new else [Finding("%s に名前が変わった" % span(new), "")] if is_test_file(new) else [
            Finding("%s に名前が変わり、テストのファイルでなくなった" % span(new), "")]
        if old.lower().endswith(".py") and new.lower().endswith(".py"):
            return found + python_findings(text(base, old), text(head, new))
        patch = run(git + ["diff", "--no-ext-diff", "--no-textconv", "-M", "-U0", "%s..%s" % (base, head), "--"]
                    + sorted({old, new}))
        if not is_code(old):  # data, a snapshot, a configuration: an added line changes what is expected too
            hunks = None if "\nBinary files " in patch else patch.partition("\n@@ ")[2] or patch
            whole = old != new and "\n@@ " not in patch and hunks is not None  # moved as it was
            return found if whole else found + [Finding("テストのデータか設定が変わった", hunks)]
        return found + text_findings(patch)
    except UnicodeDecodeError:
        return [Finding("UTF-8 で読めず、比べられない", None)]


def compare(run: Run, git: List[str], base: str, head: str) -> Tuple[str, List[Change]]:
    """(the merge base, what changed since). A copy, and a file that was no test before it was renamed, are new files."""
    start = run(git + ["merge-base", base, head]).strip()
    names = run(git + ["diff", "--no-ext-diff", "--name-status", "-z", "-M", "%s..%s" % (start, head)])
    return start, [("A", new, new) if status == "C" or (status == "R" and not is_test_file(old)) else (status, old, new)
                   for status, old, new in changes(names)]


def findings(run: Run, clone: str, base: str, head: str) -> List[Finding]:
    """One entry per existing test (or part of one) that `head` deletes or changes, compared with the merge base.

    `base` and `head` must be in the clone already (pr_diff fetches them the same way). Raises CommandError
    when git fails, so a PR that could not be compared is never treated as one without findings."""
    git = GIT + ["-C", clone] + SAFE_GIT
    for sha in (base, head):
        run(git + ["fetch", "--no-tags", "origin", sha])
    start, changed = compare(run, git, base, head)
    return [item._replace(text="%s：%s" % (span(change[1]), item.text)) for change in changed
            if is_test_file(change[1]) for item in file_findings(run, git, start, head, change)]


def file_additions(run: Run, git: List[str], base: str, head: str, change: Change) -> str:
    status, old, new = change
    try:
        after = run(git + ["show", "%s:%s" % (head, new)])
        if status == "A":
            return after
        if old.lower().endswith(".py") and new.lower().endswith(".py"):
            return python_additions(run(git + ["show", "%s:%s" % (base, old)]), after)
        patch = run(git + ["diff", "--no-ext-diff", "--no-textconv", "-M", "-U0", "%s..%s" % (base, head), "--"]
                    + sorted({old, new}))
    except (UnicodeDecodeError, CommandError):  # not text, or no file at all (a submodule)
        return UNSHOWN
    if text_findings(patch):
        return ""  # the finding shows them already
    return "\n".join(line[1:] for line in patch.partition("\n@@ ")[2].split("\n") if line.startswith("+"))


def additions(run: Run, clone: str, base: str, head: str) -> List[Added]:
    """What the PR added to the tests, by file: a check that is gone from one place may stand there now.

    Only after findings(), which fetches both commits. A line added to test data that was there is a finding already."""
    git = GIT + ["-C", clone] + SAFE_GIT
    start, changed = compare(run, git, base, head)
    parts = [(change[2], file_additions(run, git, start, head, change).strip("\n")) for change in changed
             if change[0] not in ("D", "T") and is_test_file(change[2]) and (change[0] == "A" or is_code(change[2]))]
    return [(path, text) for path, text in parts if text]


def listed(title: str, lines: Sequence[str]) -> str:
    """A list to put after the fixed lines of a comment; the first SHOWN lines and the number of the rest."""
    more = ["- ほか %d 件" % (len(lines) - SHOWN)] if len(lines) > SHOWN else []
    return "\n\n%s：\n%s" % (title, "\n".join(["- " + line for line in lines[:SHOWN]] + more))
