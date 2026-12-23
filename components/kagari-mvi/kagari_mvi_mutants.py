"""Mutants of the Python code a PR added (ADR-0019): one small wrong change each, made with `ast` only.

Pure text functions: nothing is run here. Each mutant replaces one expression or statement of a changed line, in
the text of the file, so the rest of the text stays as it is. A test suite that still passes with a mutant did not
notice that change; some mutants change nothing that can be seen (equivalent ones), so a survivor is a hint.
"""
from __future__ import annotations

import ast
import copy
import re
from typing import Any, Iterator, List, NamedTuple, Optional, Sequence, Set, Tuple

SWAPS = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
         ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.In: ast.NotIn, ast.NotIn: ast.In, ast.And: ast.Or, ast.Or: ast.And,
         ast.Add: ast.Sub, ast.Sub: ast.Add}
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.M)
TEST_PATH = re.compile(r"(?:^|/)(?:tests?|__tests__|testdata)/|(?:^|/)(?:test_[^/]*|[^/]*_test|[^/]*_?testkit|conftest)\.py$")


class Mutant(NamedTuple):
    path: str
    line: int
    node: Any  # the expression or statement it replaces
    after: str  # the wrong code
    source: str  # the whole file, without the mutant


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
    return getattr(func, "attr", getattr(func, "id", None)) in (
        "log", "print", "debug", "info", "warning", "error", "exception", "critical")


def variants(node: Any) -> Iterator[Tuple[Any, int, int]]:
    """(the wrong version of one node, first line, last line): the lines are those of the part that is wrong, so a
    condition added in the middle of a long expression is found. None for most nodes."""
    first = getattr(node, "lineno", 0)
    if isinstance(node, ast.Compare):
        sides = [node.left] + node.comparators
        for index, op in enumerate(node.ops):
            yield (swapped(node, "ops", node.ops[:index] + [SWAPS[type(op)]()] + node.ops[index + 1:]),
                   sides[index].end_lineno, sides[index + 1].lineno)
    elif isinstance(node, ast.BoolOp):
        yield swapped(node, "op", SWAPS[type(node.op)]()), node.values[0].end_lineno, node.values[-1].lineno
    elif isinstance(node, ast.BinOp) and type(node.op) in SWAPS and not joins(node):
        yield swapped(node, "op", SWAPS[type(node.op)]()), node.left.end_lineno, node.right.lineno
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        yield node.operand, first, first
    elif isinstance(node, ast.Constant) and type(node.value) in (bool, int):
        yield ast.Constant(value=not node.value if type(node.value) is bool else node.value + 1), first, first
    elif isinstance(node, ast.Return) and node.value is not None and not (
            isinstance(node.value, ast.Constant) and node.value.value is None):
        yield ast.Return(value=ast.Constant(value=None)), first, first
    elif isinstance(node, ast.Expr) and isinstance(node.value, (ast.Call, ast.Await)) and not logs(node.value):
        yield ast.Pass(), first, first


def is_main_guard(node: Any) -> bool:
    """`if __name__ == "__main__":` runs only from the command line."""
    return (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name) and node.test.left.id == "__name__")


def visited(node: Any) -> Iterator[Any]:
    """Every node that is code of its own: annotations, f-string parts and the main guard are left out."""
    if isinstance(node, (ast.JoinedStr, ast.arg)) or is_main_guard(node):
        return
    yield node
    for name, value in ast.iter_fields(node):
        if name in ("annotation", "returns", "type_comment"):
            continue
        for child in value if isinstance(value, list) else [value]:
            if isinstance(child, ast.AST):
                yield from visited(child)


def of_file(path: str, text: str, lines: Set[int]) -> Optional[List[Mutant]]:
    """Every mutant of the given lines, in the order of the file; None when the file cannot be read as Python."""
    if any(mark in text for mark in "\f\r\ufeff"):
        return None  # `ast` and the text would count lines or offsets differently
    found = []
    try:
        for node in visited(ast.parse(text)):
            for variant, first, last in variants(node):
                touched = [line for line in range(first, last + 1) if line in lines]
                if touched:
                    code = ast.unparse(ast.fix_missing_locations(variant))
                    found.append(Mutant(path, touched[0], node, code, text))
    except (SyntaxError, ValueError, RecursionError):
        return None
    return sorted(found, key=lambda mutant: mutant.line)


def built(mutant: Mutant) -> Optional[Tuple[str, str]]:
    """(the replaced code, the whole file with the mutant); None when Python does not accept the result."""
    node, data, starts = mutant.node, mutant.source.encode(), [0]  # offsets of `ast` are in UTF-8 bytes
    for line in data.split(b"\n"):
        starts.append(starts[-1] + len(line) + 1)
    begin, end = starts[node.lineno - 1] + node.col_offset, starts[node.end_lineno - 1] + node.end_col_offset
    code = "(%s)" % mutant.after if isinstance(node, ast.expr) else mutant.after
    text = (data[:begin] + code.encode() + data[end:]).decode()
    try:
        ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    return data[begin:end].decode(), text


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
