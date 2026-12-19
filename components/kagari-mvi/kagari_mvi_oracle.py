"""The target repository's oracle, read from its default branch (ADR-0016 D1/D2, #693).

The oracle is `.kumiki/oracle/` (index: `oracle.md`). Only the version on `origin/<default branch>` in
the runner's clone is read, through `git ls-tree` and `git show`: never the work tree and never the PR
branch, so a PR cannot rewrite the rules it is judged by. `*.local.md` (private clauses) and `.gitignore`
are not read. A repository without `.kumiki/oracle/oracle.md` has no oracle (`None`).
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from kagari_mvi_exec import SAFE_GIT, Blocked

Run = Callable[..., str]
ORACLE_DIR = ".kumiki/oracle/"
INDEX = ORACLE_DIR + "oracle.md"
MAX_ORACLE_CHARS = 200_000  # a larger oracle is not cut: the review is not sent
TOO_LARGE = "The oracle is too large to give to the reviewer"  # classify: OPERATIONAL
HEADING = "Oracle (the repository's standing rules, public part)"
END = "[end of the oracle]"
REVIEW_RULE = """- The prompt starts with the repository's oracle (`.kumiki/oracle/` on the default branch): rules
  that hold for every change. If the PR goes against a clause of the oracle (`never.md` and the
  others), write it under DEVIATION and quote the clause with its file name. The oracle is not a
  basis for the AC lines: judge the criteria as above.
"""


def skipped(path: str) -> bool:
    """Private clauses (`*.local.md`) and `.gitignore` are never read."""
    name = path.rsplit("/", 1)[-1]
    return name.endswith(".local.md") or name == ".gitignore"


def load(run: Run, clone: str, branch: str) -> Optional[Dict[str, Any]]:
    """The oracle on `origin/<branch>` after a fetch, or None when the repository has none.

    Returns {"branch", "version", "files"}: `version` is the SHA of the last commit that changed
    `.kumiki/oracle/`; `files` is [(path from the repository root, text)], the index first.
    Raises CommandError when the branch cannot be fetched or read."""
    if not branch:
        raise ValueError("the default branch is unknown: the oracle cannot be read")
    git = ["git", "-C", clone] + SAFE_GIT
    ref = "refs/remotes/origin/%s" % branch
    run(git + ["fetch", "--no-tags", "origin", "refs/heads/%s" % branch])  # the clone's refspec moves `ref` too
    # One commit for the list, the texts and the version, even if another fetch moves the ref meanwhile.
    tip = (run(git + ["rev-parse", "--verify", ref + "^{commit}"]) or "").strip() or ref
    listed = run(git + ["ls-tree", "-r", "-z", "--name-only", tip, "--", ORACLE_DIR]) or ""
    paths = sorted(p for p in listed.split("\0") if p.startswith(ORACLE_DIR) and not skipped(p))
    if INDEX not in paths:
        return None
    paths.remove(INDEX)
    files: List[Tuple[str, str]] = [(path, run(git + ["show", "%s:%s" % (tip, path)])) for path in [INDEX] + paths]
    version = (run(git + ["log", "-1", "--format=%H", tip, "--", ORACLE_DIR]) or "").strip()
    return {"branch": branch, "version": version, "files": files}


def section(oracle: Dict[str, Any]) -> str:
    """The oracle as the start of the reviewer's input: every file whole, under its file name."""
    parts = ["%s, from `%s` on the default branch `%s`, last changed by commit %s:\n" % (
        HEADING, ORACLE_DIR, oracle["branch"], oracle["version"])]
    for path, text in oracle["files"]:
        parts.append("--- file: %s ---\n%s\n" % (path, text.strip("\n")))
    return "".join(parts) + END + "\n\n"


def for_review(run: Run, clone: str, pr: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The oracle for the review of `pr`, with the `section` and `rule` texts for the reviewer; None without one.

    The branch is the default branch of the PR's base repository, not the PR's base or head branch.
    Blocks, cutting nothing, when the oracle is over MAX_ORACLE_CHARS."""
    oracle = load(run, clone, ((pr.get("base") or {}).get("repo") or {}).get("default_branch") or "")
    if oracle is None:
        return None
    size = sum(len(text) for _, text in oracle["files"])
    if size > MAX_ORACLE_CHARS:
        raise Blocked("%s: `%s` on `%s` has %d characters in %d files (limit %d). It is not cut, so the review "
                      "was not sent." % (TOO_LARGE, ORACLE_DIR, oracle["branch"], size, len(oracle["files"]),
                                         MAX_ORACLE_CHARS))
    return dict(oracle, section=section(oracle), rule=REVIEW_RULE)
