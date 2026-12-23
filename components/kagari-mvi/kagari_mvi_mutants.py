"""Mutants of the Python code a PR added (ADR-0019): one small wrong change each, made with `ast` only.

Pure text functions: nothing is run here. Each mutant replaces one expression or statement of a changed line, in
the text of the file, so every other line stays as it is. A test suite that still passes with a mutant did not
notice that change; some mutants change nothing that can be seen (equivalent ones), so a survivor is a hint.
"""
from __future__ import annotations

import ast
import copy
import re
from typing import Any, Iterator, List, NamedTuple, Sequence, Set, Tuple

SWAPS = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
         ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.In: ast.NotIn, ast.NotIn: ast.In, ast.And: ast.Or, ast.Or: ast.And,
         ast.Add: ast.Sub, ast.Sub: ast.Add}
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.M)
TEST_PATH = re.compile(r"(?:^|/)(?:tests?|__tests__|testdata)/|(?:^|/)(?:test_[^/]*|[^/]*_test|[^/]*_?testkit|conftest)\.py$")


class Mutant(NamedTuple):
    path: str
    line: int
    before: str  # the replaced code
    after: str
    text: str  # the whole file with the mutant
    original: str  # the whole file without it


def is_target(path: str) -> bool:
    """Python code that is not a test."""
    return path.endswith(".py") and not TEST_PATH.search(path)


def changed_lines(patch: str) -> Set[int]:
    """Line numbers, at the head, of the lines that `git diff -U0` of one file adds or changes."""
    return {start + offset for start, count in ((int(a), int(b or 1)) for a, b in HUNK.findall(patch))
            for offset in range(count)}


def swapped(node: Any, field: str, value: Any) -> Any:
    other = copy.copy(node)
    setattr(other, field, value)
    return other


def joins(node: Any) -> bool:
    """`+` between texts or lists: `-` there is a TypeError that any test notices, so it would only raise the score."""
    return isinstance(node, ast.BinOp) and any(
        isinstance(side, (ast.List, ast.Tuple, ast.JoinedStr)) or (isinstance(side, ast.Constant) and isinstance(side.value, str))
        or joins(side) for side in (node.left, node.right))


def logs(call: Any) -> bool:
    """A call that only writes a log line: tests rarely look at it, and need not."""
    func = getattr(call, "func", None)
    return getattr(func, "attr", getattr(func, "id", None)) in ("log", "print", "debug", "info", "warning")


def variants(node: Any) -> Iterator[Any]:
    """The wrong versions of one node; none for most nodes."""
    if isinstance(node, ast.Compare):
        for index, op in enumerate(node.ops):
            yield swapped(node, "ops", node.ops[:index] + [SWAPS[type(op)]()] + node.ops[index + 1:])
    elif isinstance(node, (ast.BoolOp, ast.BinOp)) and type(node.op) in SWAPS and not joins(node):
        yield swapped(node, "op", SWAPS[type(node.op)]())
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        yield node.operand
    elif isinstance(node, ast.Constant) and type(node.value) in (bool, int):
        yield ast.Constant(value=not node.value if type(node.value) is bool else node.value + 1)
    elif isinstance(node, ast.Return) and node.value is not None and not (
            isinstance(node.value, ast.Constant) and node.value.value is None):
        yield ast.Return(value=ast.Constant(value=None))
    elif isinstance(node, ast.Expr) and isinstance(node.value, (ast.Call, ast.Await)) and not logs(node.value):
        yield ast.Pass()


def visited(node: Any) -> Iterator[Any]:
    """Every node that is code of its own: annotations, f-string parts and `if __name__ == ...` are left out."""
    if isinstance(node, (ast.JoinedStr, ast.arg)) or (
            isinstance(node, ast.If) and "'__name__'" in ast.dump(node.test)):
        return
    yield node
    for name, value in ast.iter_fields(node):
        if name in ("annotation", "returns", "type_comment"):
            continue
        for child in value if isinstance(value, list) else [value]:
            if isinstance(child, ast.AST):
                yield from visited(child)


def replaced(text: str, node: Any, code: str) -> Tuple[str, str]:
    """(the code of the node, the text with `code` in its place). Offsets of `ast` are in UTF-8 bytes."""
    data, starts = text.encode(), [0]
    for line in data.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    begin, end = starts[node.lineno - 1] + node.col_offset, starts[node.end_lineno - 1] + node.end_col_offset
    return data[begin:end].decode(), (data[:begin] + code.encode() + data[end:]).decode()


def of_file(path: str, text: str, lines: Set[int]) -> List[Mutant]:
    """Every mutant of the given lines, in the order of the file; [] when the file does not parse."""
    if "\f" in text or "\r" in text or text.startswith("\ufeff"):
        return []  # `ast` and the text would count lines or offsets differently
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return []
    found, original = [], ast.dump(tree)
    for node in visited(tree):
        if getattr(node, "lineno", None) not in lines:
            continue
        for variant in variants(node):
            code = ast.unparse(ast.fix_missing_locations(variant))
            before, after = replaced(text, node, "(%s)" % code if isinstance(variant, ast.expr) else code)
            try:
                same = ast.dump(ast.parse(after)) == original
            except SyntaxError:
                continue
            if not same:
                found.append(Mutant(path, node.lineno, before, code, after, text))
    return sorted(found, key=lambda mutant: mutant.line)


def spread(mutants: Sequence[Mutant]) -> List[Mutant]:
    """The same mutants in a fixed order that covers the whole change early: only the first ones may be run."""
    order: List[int] = []
    seen: Set[int] = set()
    step = len(mutants)
    while len(order) < len(mutants):
        step = max(step // 2, 1)
        for index in range(0, len(mutants), step):
            if index not in seen:
                seen.add(index)
                order.append(index)
    return [mutants[index] for index in order]
