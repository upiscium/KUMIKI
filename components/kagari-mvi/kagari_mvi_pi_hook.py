#!/usr/bin/env python3
"""The decision behind the Pi extension's `tool_call` hook (#433): the Claude path's ledger rules for Pi.

Pi has no approval step. kagari_mvi_pi_ext.mjs runs this file for every tool call, as the agent user, and blocks
the call unless the answer is `{"block": false}`. Any failure here exits 2 (the extension blocks that too).
It asks the same `ledger.decide` the Claude hook asks (DENIED_COMMANDS, protected files, the run's grants), and
adds what Claude's `permissions.allow` does by rule: no write outside the worktree.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
from typing import Any, Dict, Optional, Sequence, Tuple

import kagari_mvi_ledger as ledger

PI_TO_CLAUDE = {"bash": "Bash", "edit": "Edit", "write": "Write"}
FREE_TOOLS = ("read",)  # reading is not limited here (as Claude's `Read`)


def inside(path: str, root: str) -> bool:
    real, base = os.path.realpath(path), os.path.realpath(root)
    return real == base or real.startswith(base.rstrip("/") + "/")


def verdict(block: bool, reason: str = "") -> Dict[str, Any]:
    return {"block": block, "reason": reason}


def judge(grants_path: str, worktree: str, event: Dict[str, Any], now: datetime.datetime
          ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """(verdict, tool input for the audit, the matching grant). Unknown tools are blocked."""
    name = str(event.get("toolName", ""))
    given = event.get("input")
    given = given if isinstance(given, dict) else {}
    if name in FREE_TOOLS:
        return verdict(False), None, None
    if name not in PI_TO_CLAUDE:
        return verdict(True, "the tool `%s` is not allowed in a KAGARI run" % name), given, None
    tool_input = dict(given)
    if name != "bash":
        raw = str(given.get("path") or given.get("file_path") or "")
        if not raw or raw.startswith("~"):
            return verdict(True, "the path `%s` cannot be checked" % raw), given, None
        absolute = os.path.normpath(os.path.join(worktree, raw))
        if not inside(absolute, worktree):
            return verdict(True, "writing outside the worktree is not allowed: %s" % raw), given, None
        tool_input["file_path"] = absolute
    decision, grant, why = ledger.decide(ledger.load(grants_path), PI_TO_CLAUDE[name], tool_input, now,
                                         ledger.load_protected(grants_path))
    if decision == "deny":
        return verdict(True, why), given, None
    return verdict(False, why), given, grant


def hook(grants_path: str, audit_path: str, worktree: str, stdin: str,
         now: Optional[datetime.datetime] = None) -> Tuple[str, int]:
    """(stdout, exit code); the audit gets every deny and every ledger allow."""
    try:
        now = now or ledger.utcnow()
        if not os.path.isfile(grants_path):  # ledger.load would read a missing snapshot as "no grants"
            raise FileNotFoundError("the grants snapshot %s does not exist" % grants_path)
        event = json.loads(stdin)
        if not isinstance(event, dict):
            raise ValueError("the event is not an object")
        answer, given, grant = judge(grants_path, worktree, event, now)
        if given is not None and (answer["block"] or grant):
            with open(audit_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"time": ledger.stamp(now), "tool": PI_TO_CLAUDE.get(str(event.get("toolName")), "?"),
                                         "input": given, "decision": "deny" if answer["block"] else "allow",
                                         "grant": grant.get("id") if grant else None}, ensure_ascii=False) + "\n")
        return json.dumps(answer), 0
    except Exception as error:  # noqa: BLE001 - fail closed
        print("kagari pi hook failed: %s" % error, file=sys.stderr)
        return "", 2


def main(argv: Sequence[str]) -> int:
    if len(argv) != 3:
        print("usage: kagari_mvi_pi_hook.py GRANTS AUDIT WORKTREE < event.json", file=sys.stderr)
        return 2
    out, code = hook(argv[0], argv[1], argv[2], sys.stdin.read())
    if out:
        print(out)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
