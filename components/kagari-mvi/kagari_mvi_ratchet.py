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
from typing import Any, Callable, Dict, List, Sequence, Tuple

from kagari_mvi_exec import SAFE_GIT

Run = Callable[..., str]
Change = Tuple[str, str, str]  # status letter, path at the merge base, path at the head
TEST_DIRS = ("test", "tests", "__tests__")  # everything below is a test file: data and snapshots too
SPEC_DIRS = ("spec", "specs", "e2e")  # code only: a `specs/` directory often holds design documents
TEST_NAME = re.compile(r"(?:^|[_.\-])(?:tests?|specs?|testkit|testutils?|conftest)(?:[_.\-]|$)", re.I)
CAMEL_NAME = re.compile(r"(?:[a-z0-9]Tests?|[a-z0-9]Spec)$")  # FooTest.java, FooTests.cs
DOCUMENTS = (".md", ".rst", ".adoc", ".txt")
CODE = (".py", ".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".rs", ".go", ".java", ".kt", ".cs", ".swift",
        ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".svelte", ".vue", ".rb", ".php", ".sh", ".bash", ".bats",
        ".lua", ".nix", ".zig")
# An added line that turns off a test that is already there (languages other than Python).
SWITCHED_OFF = re.compile(
    r"\b(?:it|test|describe|context|suite)\s*\.\s*(?:skip|only|todo|fixme|failing)\b|\bx(?:it|test|describe)\s*\("
    r"|\bDISABLED_\w|\bGTEST_SKIP\b|#\[\s*ignore\b|\bt\.Skip(?:f|Now)?\s*\(|@(?:Ignore|Disabled)\b|\bSKIP\s*\(")
# Added to an existing Python test file, these act on the tests that are already there.
ACTS_ON_ALL = re.compile(r"(?:set_?up|tear_?down)|load_tests$|pytest_|pytestmark$|collect_ignore|__test__$", re.I)
SHOWN = 20  # findings listed in the comment


def is_test_file(path: str) -> bool:
    """By the path only: repositories do not declare where their tests are."""
    parts = path.split("/")
    stem, ext = os.path.splitext(parts[-1])
    if stem.upper() == "README":
        return False
    if any(part.lower() in TEST_DIRS for part in parts[:-1]):
        return True
    if ext.lower() in DOCUMENTS:
        return False
    if ext.lower() in CODE and any(part.lower() in SPEC_DIRS for part in parts[:-1]):
        return True
    return bool(TEST_NAME.search(stem) or CAMEL_NAME.search(stem))


def without_docstring(node: Any) -> str:
    """The code of a function as text: no comments, no line numbers, no docstring."""
    if ast.get_docstring(node, clean=False) is not None:
        node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(node)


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
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            items = [(node.targets[0].id, ast.dump(node))]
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
        old, new = units(ast.parse(before).body), units(ast.parse(after).body)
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
    for name in new:
        if name not in old and ACTS_ON_ALL.match(name.rsplit(".", 1)[-1]) and (
                "." not in name or name.rsplit(".", 1)[0] in old):  # in the module, or in a class that was there
            found.append("既存のテストにも効く `%s` が足された" % name)
    return found


def text_findings(numstat: str, patch: str) -> List[str]:
    """For a code file in another language: lines that are gone, or an added line that turns a test off."""
    deleted = (numstat.split("\t") + ["0"])[1]  # no output: only the file mode changed
    if deleted != "0":
        return ["既存の行が %s 行、消えたか変わった" % (deleted if deleted.isdigit() else "?")]
    added = [line[1:] for line in patch.split("\n") if line.startswith("+") and not line.startswith("+++")]
    off = next((line.strip() for line in added if SWITCHED_OFF.search(line)), None)
    return ["テストを止める行が足された（%s）" % off[:80].replace("`", "'")] if off else []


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
        return []
    if status == "D":
        return ["ファイルごと削除された"]
    if status == "T":
        return ["ファイルの種類が変わった"]
    found = [] if old == new else ["`%s` に名前が変わった" % new] if is_test_file(new) else [
        "`%s` に名前が変わり、テストのファイルでなくなった" % new]
    ext = os.path.splitext(old)[1].lower()
    if ext == ".py" and new.lower().endswith(".py"):
        return found + python_findings(*(run(git + ["show", "%s:%s" % side]) for side in ((base, old), (head, new))))
    if ext not in CODE:  # data, a snapshot, a configuration: an added line changes what is expected too
        return found + ["テストのデータか設定が変わった"] if old == new else found
    compare = git + ["diff", "--no-ext-diff", "--no-textconv", "-M"]
    span = ["%s..%s" % (base, head), "--"] + sorted({old, new})
    return found + text_findings(run(compare + ["--numstat"] + span), run(compare + ["-U0"] + span))


def findings(run: Run, clone: str, base: str, head: str) -> List[str]:
    """One line per existing test (or part of one) that `head` deletes or changes, compared with the merge base.

    `base` and `head` must be in the clone already (pr_diff fetches them the same way). Raises CommandError
    when git fails, so a PR that could not be compared is never treated as one without findings."""
    git = ["git", "-C", clone] + SAFE_GIT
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
            found += ["`%s`：%s" % (change[1].replace("`", "'").replace("\n", " "), text) for text in what]
    return found


def ask_reason(found: Sequence[str]) -> str:
    return "既存のテストを消したか変えている（%d 件）。テストが通っても、前と同じことを保証しているとは限らない" % len(found)


def ask_details(found: Sequence[str]) -> str:
    """The list for the comment, after the fixed lines of ask_body."""
    more = ["- ほか %d 件" % (len(found) - SHOWN)] if len(found) > SHOWN else []
    return "\n\n消したか変えた既存のテスト：\n" + "\n".join(["- " + line for line in found[:SHOWN]] + more)
