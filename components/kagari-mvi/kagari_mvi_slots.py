"""Host-wide slots (#436 stage 3a): at most N agents run at once on this host.

N is one integer (1..16) in the host file `/etc/kagari-mvi/slots`; a missing or bad file means 1 and the
reason is logged. A slot is `<workdir>/locks/slots/slot-<i>`, taken with flock(LOCK_EX | LOCK_NB) like the
per-Issue lock (kagari_mvi_lock.py), so the OS frees it when the process dies and the limit does not depend
on how the worker was started. The directory is the runner's (0700). Only the slot number and the Issue
number are logged.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
from typing import Any, Callable, Dict, List, Optional, Tuple

import kagari_mvi_consts as consts
import kagari_mvi_lock as lock

CONFIG = "/etc/kagari-mvi/slots"
MAX_SLOTS = consts.MAX_SLOTS  # a typo guard, not a capacity (kagari_mvi_consts.py)


def read_slots(path: str, log: Callable[[str], None]) -> int:
    """N from the file; 1 (with the reason logged) when it is missing, empty or not an integer in 1..16."""
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.readline().strip()
    except (OSError, UnicodeDecodeError) as error:
        log("slots: %s cannot be read (%s); using 1" % (path, error.__class__.__name__))
        return 1
    try:
        count = int(text) if text.isascii() else None
    except ValueError:
        count = None
    if count is None or not 1 <= count <= MAX_SLOTS:
        log("slots: %s must hold one integer from 1 to %d; using 1" % (path, MAX_SLOTS))
        return 1
    return count


def slots_dir(workdir: str) -> str:
    return os.path.join(workdir, "locks", "slots")


def acquire(workdir: str, count: int, number: int, log: Callable[[str], None]) -> Optional[Tuple[int, int]]:
    """(descriptor, slot number) of the first free slot; None at once when all are held."""
    folder = slots_dir(workdir)
    lock.ensure_private_dirs(os.path.join(folder, "slot-1"))
    for index in range(1, count + 1):
        descriptor = os.open(os.path.join(folder, "slot-%d" % index), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(descriptor)
            continue
        log("#%d slot %d acquired" % (number, index))
        return descriptor, index
    return None


def release(packed: Tuple[int, int], number: int, log: Callable[[str], None]) -> None:
    os.close(packed[0])  # closing releases the flock
    log("#%d slot %d released" % (number, packed[1]))


def pick(stack: contextlib.ExitStack, workdir: str, slug: str, issues: List[Dict[str, Any]],
         log: Callable[[str], None], config: str = CONFIG) -> Optional[Dict[str, Any]]:
    """The oldest lockable Issue, with a slot, both held until `stack` closes; None if none or no slot.

    The slot comes after the Issue lock. Without a free slot the Issue lock is let go and no label is touched."""
    inner = contextlib.ExitStack()
    issue = lock.pick_locked(inner, workdir, slug, issues, log)
    if issue is None:
        inner.close()
        return None
    try:
        packed = acquire(workdir, read_slots(config, log), issue["number"], log)
    except BaseException:
        inner.close()
        raise
    if packed is None:
        log("#%d no free slot" % issue["number"])
        inner.close()
        return None
    stack.push(inner)  # released last: the Issue lock outlives the slot
    stack.callback(release, packed, issue["number"], log)
    return issue
