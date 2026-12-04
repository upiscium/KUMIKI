"""The generated service's shell body and the `OWNER/REPO LOGIN [WORKERS]` line (#436 3c).

Imports nothing from KAGARI, so host and targets can both use it. `$$` and no `%` / `'` in the
script: systemd reads `$$` as `$`, and the body sits inside `sh -c '...'`.
"""
from __future__ import annotations

import re
from typing import List

import kagari_mvi_consts as consts

MAX_WORKERS = consts.MAX_WORKERS  # a typo guard, not a capacity (kagari_mvi_consts.py)
if type(MAX_WORKERS) is not int or not 1 <= MAX_WORKERS <= 9:  # #602: [1-N] below is a one-digit character class
    raise ValueError("MAX_WORKERS must be an integer 1..9, got %r: the WORKERS check is a one-digit "
                     "character class, so it must be 9 or less (WORKERS の検査は 1 桁の文字クラスのため、9 以下)"
                     % (MAX_WORKERS,))
VALID = re.compile("[1-%d]" % MAX_WORKERS)
USAGE = str(consts.USAGE_LIMIT_EXIT)


def workers_of(fields: List[str]) -> int:
    """Workers of a split target line: 1 when omitted, 1..MAX_WORKERS as given, 0 when the line is invalid."""
    if len(fields) < 1 or len(fields) > 3:
        return 0
    if len(fields) < 3:
        return 1
    return int(fields[2]) if VALID.fullmatch(fields[2]) else 0


def loop(cmd: str, targets: str) -> str:
    """Start every row's WORKERS work-once at once, wait for all, then update-once, then cleanup-once, each in order.

    Exit USAGE_LIMIT_EXIT, 3 (usage limit, #481) is not a failure; any other non-zero code makes the service fail
    (and is logged with the repository), without stopping any other row or call.
    """
    work = ('( %s work-once --repo "$$r" --workdir /srv/kagari --allow-actor "$$a" </dev/null; c=$$?; '
            '[ $$c -eq %s ] && exit 0; [ $$c -eq 0 ] || echo "kagari-mvi: work-once failed (exit $$c): $$r" >&2; '
            'exit $$c ) &' % (cmd, USAGE))
    return ('rc=0; repos=""; pids=""; set -f; '
            'while read -r r a w x || [ -n "$$r" ]; do case "$$r" in ""|"#"*) continue;; esac; '
            'case "$$w" in "") k=1;; [1-' + str(MAX_WORKERS) + ']) k=$$w;; *) k=0;; esac; '
            'if [ "$$k" = 0 ] || [ -n "$$x" ]; then '
            'echo "kagari-mvi: invalid WORKERS, row not run: $$r $$a $$w $$x" >&2; rc=1; continue; fi; '
            'repos="$$repos $$r"; n=0; while [ $$n -lt $$k ]; do n=$$((n+1)); ' + work + ' pids="$$pids $$!"; done; '
            'done < ' + targets + '; '
            'for p in $$pids; do wait $$p || rc=1; done; '
            'for r in $$repos; do %s update-once --repo "$$r" --workdir /srv/kagari </dev/null '
            '|| [ $$? -eq %s ] || rc=1; done; '
            'for r in $$repos; do %s cleanup-once --repo "$$r" --workdir /srv/kagari </dev/null '
            '|| [ $$? -eq %s ] || rc=1; done; exit $$rc' % (cmd, USAGE, cmd, USAGE))
