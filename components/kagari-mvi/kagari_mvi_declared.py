"""Permissions an Issue body declares for its own run (#431, ADR-0010 D2).

`### 追加で許可する操作` lists `- bash: <command>` and `- edit: <absolute path>` lines (#567). They are never written to the ledger: run-once puts
grants made from them into this run's snapshot only (scope `issue`). Approval is the consent; a later body edit
stops the run (#422). Only the body is read, never a comment.
"""
from __future__ import annotations

import datetime
import fnmatch
import re
from typing import Any, Dict, List, Optional, Tuple

import kagari_mvi_consts as consts
import kagari_mvi_ledger as ledger
import kagari_mvi_shell as shell
from kagari_mvi_issue import section_text

HEADING = re.compile(r"^#{2,6}[ \t]*(?:追加で許可する操作|Additional permissions)[ \t]*$", re.M | re.I)
WIDER = re.compile(r"scope|スコープ|リポジトリ全体|ホスト全体|repo-wide|host-wide|--repo\b|--scope", re.I)


def declared(body: Optional[str]) -> Optional[List[str]]:
    """The non-blank lines of the section; None without the heading."""
    text = section_text(body, HEADING)
    if text is None:
        return None
    return [line.strip() for line in text.splitlines() if line.strip()]


def edit_problem(path: str) -> Optional[str]:
    """Same checks as `ledger add --kind edit`, plus `..` and protected files (the hook refuses those anyway)."""
    if not path.startswith("/"):
        return "an edit path must be absolute"
    if ".." in path.split("/"):
        return "an edit path must not contain `..`"
    if ledger.broad_edit_match(path):
        return "the edit path is too broad (`/*`, `**`, or a glob without two fixed directories)"
    if "" in path.split("/")[1:]:
        return "an edit path must not contain `//` or end with `/`"
    if ledger.protected_path(path):
        return "a protected file (CLAUDE.md, .claude/, workflows ...) cannot be allowed"
    if own_file(path):
        return "the ledger, a run's snapshot, audit or the hook file cannot be allowed"
    parts = path.split("/")  # ["", "tmp", name, ..., file]: the parent directory must be below /tmp (#574)
    if len(parts) < 4 or parts[1] != "tmp" or not parts[2] or re.search(r"[*?\[]", parts[2]) or "" in parts[2:]:
        return ("an edit path must be `/tmp/<name>/...` (the parent directory is opened for reading by `--add-dir`, "
                "so it must be a directory below /tmp)")
    return None


OWN_NAMES = ("x.grants.json", "x.audit.jsonl", "ledger.json", "kagari_mvi_ledger.py")


def own_file(path: str) -> bool:
    """The runner's own files: the ledger, a run's snapshot and audit, the hook script. A glob counts if it could match."""
    last = path.split("/")[-1]
    return (last.endswith((".grants.json", ".audit.jsonl")) or last in OWN_NAMES[2:]
            or (last.startswith("kagari_mvi") and last.endswith(".py"))
            or (any(c in last for c in ledger.GLOB_CHARS) and any(fnmatch.fnmatchcase(n, last) for n in OWN_NAMES))
            or "kagari-mvi" in path.split("/")[:-1])


def problem(line: str) -> Optional[str]:
    """Why a declared line cannot be used, or None. Same rules as `ledger add --kind bash`."""
    bullet = re.match(r"^[-*]\s+(.*)$", line)
    if not bullet or not bullet.group(1).strip():
        return "not a one-line bullet with text, or empty"
    kind, sep, match = bullet.group(1).partition(":")
    kind = kind.strip().lower()
    if not sep or kind not in ("bash", "edit"):
        return "only `bash: <command>` and `edit: <absolute path>` are supported"
    match = match.strip().strip("`").strip()
    if not match:
        return "empty command" if kind == "bash" else "empty path"
    if WIDER.search(match):
        return "the scope cannot be widened from an Issue (this Issue's run only)"
    if kind == "edit":
        return edit_problem(match)
    if match == "*" or shell.simple_argv(match) in (None, [], ["*"]):
        return "must be one plain command (no &&, ;, |, redirects or substitutions; not `*` alone)"
    if shell.command_denied(match):
        return "`%s` is denied: no grant can allow it" % shell.command_denied(match)
    if shell.unreadable_ssh(shell.simple_argv(match)):
        return "unreadable ssh command"
    return None


def problems(body: Optional[str]) -> List[str]:
    clean = lambda text: ledger.quiet(text[:80].replace("`", "'").replace("\n", " "))  # noqa: E731
    return ["`%s`: %s" % (clean(line), why) for line in declared(body) or []
            for why in [problem(line)] if why]


def items(body: Optional[str]) -> List[Tuple[str, str]]:
    """(kind, match) of the valid lines."""
    found = []
    for line in declared(body) or []:
        if problem(line) is None:
            kind, _, match = re.match(r"^[-*]\s+(.*)$", line).group(1).partition(":")  # type: ignore[union-attr]
            found.append((kind.strip().lower(), match.strip().strip("`").strip()))
    return found


def matches(body: Optional[str]) -> List[str]:
    """The operations declared (valid lines only): a bash command, or `edit: <path>`."""
    return [m if k == "bash" else "%s: %s" % (k, m) for k, m in items(body)]


def edit_dirs(body: Optional[str]) -> List[str]:
    """Parent directories of the declared edit paths that passed `edit_problem` (for `--add-dir`, #569)."""
    found: List[str] = []
    for kind, match in items(body):
        parent = match.rsplit("/", 1)[0] or "/"
        if kind == "edit" and parent not in found:
            found.append(parent)
    return found


def grants(body: Optional[str], repo: str, number: int, now: datetime.datetime) -> List[Dict[str, Any]]:
    expires = ledger.stamp(now + datetime.timedelta(days=1))
    return [{"id": "issue-%d-decl-%d" % (number, i), "kind": kind, "match": match, "scope": "issue",
             "repo": repo, "issue": number, "expires": expires, "created": ledger.stamp(now),
             "reason": "declared in the Issue body", "revoked": None, "declared": True}
            for i, (kind, match) in enumerate(items(body), start=1)]


def report(commands: List[str], allowed: List[Dict[str, Any]]) -> str:
    """Comment section: the operations this Issue's declaration allowed, and what was actually used."""
    if not commands:
        return ""
    clean = lambda text: ledger.quiet(str(text)[:200].replace("`", "'").replace("\n", " "))  # noqa: E731
    lines = ["", "Operations allowed by this Issue's declaration (`### 追加で許可する操作`, this run only):", ""]
    lines += ["- `%s`" % clean(command) for command in commands[:ledger.MAX_LISTED * consts.LISTED_COMMAND_FACTOR]]
    used = [r for r in allowed if str(r.get("grant", "")).startswith("issue-") and "-decl-" in str(r.get("grant"))]
    lines += ["", "Declared operations actually used (audit):", ""]
    lines += ["- `%s`" % clean(ledger.describe(r.get("tool", ""), r.get("input") or {})) for r in used[:20]] or ["- none"]
    return "\n".join(lines) + "\n"
