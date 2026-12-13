"""The PR diff for the independent review, built by `git diff base...head` in the runner's clone (#655).

GitHub's diff API refuses PRs over 300 files, so the API is not used. Files that were only
deleted are listed by path (counted per directory), after the diffs of added, changed and
renamed files, so that the length cut in kagari_mvi_exec never hides an edit behind deletions.
"""
from __future__ import annotations

import collections
import os
from typing import Callable, List, Sequence

from kagari_mvi_exec import SAFE_GIT, CommandError

Run = Callable[..., str]
LIST_LIMIT = 200  # directories listed in full; the rest are folded into one line


def deleted_summary(paths: Sequence[str]) -> str:
    counts = collections.Counter(os.path.dirname(p) or "." for p in paths)
    lines = ["%s/ (%d files)" % (d, n) for d, n in sorted(counts.items())]
    if len(lines) > LIST_LIMIT:
        rest = sum(counts.values()) - sum(n for _, n in sorted(counts.items())[:LIST_LIMIT])
        lines = lines[:LIST_LIMIT] + ["... and %d more files in %d more directories"
                                      % (rest, len(lines) - LIST_LIMIT)]
    return "\n".join(lines)


def pr_diff(run: Run, clone: str, base: str, head: str) -> str:
    """Raises CommandError when base or head cannot be fetched or diffed."""
    git = ["git", "-C", clone] + SAFE_GIT
    for sha in (base, head):
        run(git + ["fetch", "--no-tags", "origin", sha])
    span = "%s...%s" % (base, head)
    deleted = [p for p in run(git + ["diff", "--no-ext-diff", "--diff-filter=D", "--name-only", "-z", span]
                              ).split("\0") if p]
    body = run(git + ["diff", "--no-ext-diff", "--find-renames", "--diff-filter=d", span])
    if not deleted:
        return body
    note = ("NOTE: %d deleted files are not shown as diffs; they are listed by directory at the end. "
            "Deleted files do not exist in the review directory.\n" % len(deleted))
    parts: List[str] = [note, body]
    if body and not body.endswith("\n"):
        parts.append("\n")
    parts.append("Deleted files (paths only):\n%s\n" % deleted_summary(deleted))
    return "".join(parts)
