"""The generated service's shell body and the `OWNER/REPO LOGIN [WORKERS] [plan=N[,N]]` line (#436 3c, #646).

Imports nothing from KAGARI, so host and targets can both use it. `$$` and no `%` / `'` in the
script: systemd reads `$$` as `$`, and the body sits inside `sh -c '...'`.
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

import kagari_mvi_consts as consts

ORIENTATION_DIR = "/srv/kagari/orientation"  # = kagari_mvi_orientation.DEFAULT_DIR (a test keeps them equal)
MAX_WORKERS = consts.MAX_WORKERS  # a typo guard, not a capacity (kagari_mvi_consts.py)
if type(MAX_WORKERS) is not int or not 1 <= MAX_WORKERS <= 9:  # #602: [1-N] below is a one-digit character class
    raise ValueError("MAX_WORKERS must be an integer 1..9, got %r: the WORKERS check is a one-digit "
                     "character class, so it must be 9 or less (WORKERS の検査は 1 桁の文字クラスのため、9 以下)"
                     % (MAX_WORKERS,))
VALID = re.compile("[1-%d]" % MAX_WORKERS)
USAGE = str(consts.USAGE_LIMIT_EXIT)


PLAN = re.compile(r"plan=([1-9][0-9]*(?:,[1-9][0-9]*){0,4})")  # 1..5 positive integers (#646)


def split_plan(fields: List[str]) -> Tuple[List[str], Optional[str]]:
    """(the fields without a trailing `plan=...` field, that field or None). The plan is the 3rd or 4th field."""
    if len(fields) >= 3 and fields[-1].startswith("plan="):
        return fields[:-1], fields[-1]
    return fields, None


def plans_of(fields: List[str]) -> Optional[List[int]]:
    """The plan Issues of a split target line: [] when there is no `plan=`, None when it is malformed."""
    plan = split_plan(fields)[1]
    if plan is None:
        return []
    found = PLAN.fullmatch(plan)
    return [int(n) for n in found.group(1).split(",")] if found else None


def workers_of(fields: List[str]) -> int:
    """Workers of a split target line: 1 when omitted, 1..MAX_WORKERS as given, 0 when the line is invalid.
    A malformed `plan=` does not invalidate the row (principle 8): see plans_of."""
    fields = split_plan(fields)[0]
    if len(fields) < 1 or len(fields) > 3:
        return 0
    if len(fields) < 3:
        return 1
    return int(fields[2]) if VALID.fullmatch(fields[2]) else 0


# `github core used` of the token before and after the run (#612); GitHub does not count `rate_limit` itself.
# `used` prints the number, or logs why it cannot and prints nothing; the run goes on either way.
USED = ('set -f; used() { o=$$(gh api rate_limit --jq .resources.core.used 2>&1); c=$$?; o=$$(echo $$o); '
        'if [ $$c -ne 0 ]; then echo "kagari-mvi: github core used unreadable (gh exit $$c): $$o" >&2; return; fi; '
        'case "$$o" in ""|*[!0-9]*) echo "kagari-mvi: github core used unreadable (not a number): $$o" >&2; '
        'return;; esac; echo $$o; }; u0=$$(used); ')
MEASURED = ('u1=$$(used); if [ -n "$$u0" ] && [ -n "$$u1" ]; '
            'then echo "kagari-mvi: github core used: $$u0 -> $$u1 (+$$((u1-u0)))"; '
            'else echo "kagari-mvi: github core used: not measured (reason above)" >&2; fi; ')


# `plan_ok V`: V is 1..5 positive integers (no leading zero) joined by commas; nothing else reaches a command.
PLAN_OK = ('plan_ok() { case "$$1" in ""|*[!0-9,]*|,*|*,) return 1;; esac; '
           '( IFS=,; set -- $$1; [ $$# -le 5 ] || exit 1; for n; do case "$$n" in ""|0*) exit 1;; esac; done ); }; ')


def loop(cmd: str, targets: str) -> str:
    """Start every row's WORKERS work-once at once, wait for all, then update-once, merge-once, orientation-once,
    cleanup-once.

    Exit USAGE_LIMIT_EXIT, 3 (usage limit, #481) is not a failure; any other non-zero code makes the service fail
    (and is logged with the repository), without stopping any other row or call. orientation-once never fails the
    service (#612, principle 8): its failure is only logged. merge-once (#697) is the same: a failure is logged
    and nothing else stops. The GitHub calls of the run are logged (#612).
    """
    work = ('( %s work-once --repo "$$r" --workdir /srv/kagari --allow-actor "$$a" </dev/null; c=$$?; '
            '[ $$c -eq %s ] && exit 0; [ $$c -eq 0 ] || echo "kagari-mvi: work-once failed (exit $$c): $$r" >&2; '
            'exit $$c ) &' % (cmd, USAGE))
    return (USED + PLAN_OK + 'rc=0; repos=""; plans=""; pids=""; set -f; '
            'while read -r r a w x || [ -n "$$r" ]; do case "$$r" in ""|"#"*) continue;; esac; '
            'pl=""; case "$$w" in plan=*) pl=$$w; w="";; esac; '
            'case "$$x" in plan=*) if [ -z "$$pl" ] && case "$$x" in *[[:space:]]*) false;; esac; '
            'then pl=$$x; x=""; fi;; esac; '
            'case "$$w" in "") k=1;; [1-' + str(MAX_WORKERS) + ']) k=$$w;; *) k=0;; esac; '
            'if [ "$$k" = 0 ] || [ -n "$$x" ]; then '
            'echo "kagari-mvi: invalid WORKERS, row not run: $$r $$a $$w $$x" >&2; rc=1; continue; fi; '
            'if [ -n "$$pl" ]; then if plan_ok "$${pl#plan=}"; then plans="$$plans $$r=$${pl#plan=}"; '
            'else echo "kagari-mvi: invalid plan=, orientation-once runs without --plan-issue: $$r $$pl" >&2; fi; fi; '
            'repos="$$repos $$r"; n=0; while [ $$n -lt $$k ]; do n=$$((n+1)); ' + work + ' pids="$$pids $$!"; done; '
            'done < ' + targets + '; '
            'for p in $$pids; do wait $$p || rc=1; done; '
            'for r in $$repos; do %s update-once --repo "$$r" --workdir /srv/kagari </dev/null '
            '|| [ $$? -eq %s ] || rc=1; done; '
            'for r in $$repos; do %s merge-once --repo "$$r" --workdir /srv/kagari </dev/null; c=$$?; '
            '[ $$c -eq 0 ] || [ $$c -eq %s ] || echo "kagari-mvi: merge-once failed (exit $$c, service not failed): $$r" >&2; done; '
            'for r in $$repos; do p=""; for q in $$plans; do case "$$q" in "$$r="*) p=$${q##*=};; esac; done; '
            'pa=$$(IFS=,; o=""; for n in $$p; do o="$$o --plan-issue $$n"; done; echo "$$o"); '
            '%s orientation-once --repo "$$r" --out-dir %s $$pa </dev/null; c=$$?; '
            '[ $$c -eq 0 ] || echo "kagari-mvi: orientation-once failed (exit $$c, service not failed): $$r" >&2; done; '
            'for r in $$repos; do %s cleanup-once --repo "$$r" --workdir /srv/kagari </dev/null '
            '|| [ $$? -eq %s ] || rc=1; done; ' + MEASURED + 'exit $$rc'
            ) % (cmd, USAGE, cmd, USAGE, cmd, ORIENTATION_DIR, cmd, USAGE)
