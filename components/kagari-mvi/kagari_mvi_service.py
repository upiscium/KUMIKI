"""The generated service's shell body and the `OWNER/REPO LOGIN [WORKERS]` line (#436 3c).

Imports nothing from KAGARI, so host and targets can both use it. `$$` and no `%` / `'` in the
script: systemd reads `$$` as `$`, and the body sits inside `sh -c '...'`.
"""
from __future__ import annotations

import re
from typing import List

MAX_WORKERS = 8
VALID = re.compile(r"[1-8]")


def workers_of(fields: List[str]) -> int:
    """Workers of a split target line: 1 when omitted, 1..8 as given, 0 when the line is invalid."""
    if len(fields) < 1 or len(fields) > 3:
        return 0
    if len(fields) < 3:
        return 1
    return int(fields[2]) if VALID.fullmatch(fields[2]) else 0


def loop(cmd: str, targets: str) -> str:
    """Start every row's WORKERS work-once at once, wait for all, then cleanup-once in order.

    Exit 3 (usage limit, #481) is not a failure; any other non-zero code makes the service fail
    (and is logged with the repository), without stopping any other row or call.
    """
    work = ('( %s work-once --repo "$$r" --workdir /srv/kagari --allow-actor "$$a" </dev/null; c=$$?; '
            '[ $$c -eq 3 ] && exit 0; [ $$c -eq 0 ] || echo "kagari-mvi: work-once failed (exit $$c): $$r" >&2; '
            'exit $$c ) &' % cmd)
    return ('rc=0; repos=""; pids=""; set -f; '
            'while read -r r a w x || [ -n "$$r" ]; do case "$$r" in ""|"#"*) continue;; esac; '
            'case "$$w" in "") k=1;; [1-8]) k=$$w;; *) k=0;; esac; '
            'if [ "$$k" = 0 ] || [ -n "$$x" ]; then '
            'echo "kagari-mvi: invalid WORKERS, row not run: $$r $$a $$w $$x" >&2; rc=1; continue; fi; '
            'repos="$$repos $$r"; n=0; while [ $$n -lt $$k ]; do n=$$((n+1)); ' + work + ' pids="$$pids $$!"; done; '
            'done < ' + targets + '; '
            'for p in $$pids; do wait $$p || rc=1; done; '
            'for r in $$repos; do %s cleanup-once --repo "$$r" --workdir /srv/kagari </dev/null '
            '|| [ $$? -eq 3 ] || rc=1; done; exit $$rc' % cmd)
