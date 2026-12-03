"""Per-Issue host-local locks (#436 stage 2): one Issue is handled by one process at a time.

`<workdir>/locks/<owner>__<repo>/issue-<N>.lock`, taken with flock(LOCK_EX | LOCK_NB). The OS drops
the lock when the process dies, so a crash never leaves an Issue unobtainable. This excludes only on
this host; the label stays the source of truth on GitHub. The directories are owned by the runner
(0700), out of the agent's sight. Nothing but the repository slug and the Issue number is in a path.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import re
import time
from typing import Any, Callable, Dict, Iterator, List, Optional

from kagari_mvi_exec import Blocked  # noqa: E402

CLONE_WAIT, CLONE_POLL, CLONE_LOG_AFTER = 120.0, 0.05, 1.0
PUSH_WAIT = 120.0  # seconds to wait for another run's `git push` of the same repository
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def lock_path(workdir: str, slug: str, number: int) -> str:
    """The lock file of one Issue; refuses a slug that could leave `<workdir>/locks`."""
    if not SLUG.match(slug) or isinstance(number, bool) or not isinstance(number, int):
        raise ValueError("unsafe lock name: %r #%r" % (slug, number))
    return os.path.join(workdir, "locks", slug, "issue-%d.lock" % number)


def ensure_private_dirs(path: str) -> None:
    locks = os.path.dirname(os.path.dirname(path))
    for folder in (locks, os.path.dirname(path)):
        os.makedirs(folder, mode=0o700, exist_ok=True)
        if os.stat(folder).st_mode & 0o7777 != 0o700:
            os.chmod(folder, 0o700)
    if os.path.commonpath([os.path.realpath(path), os.path.realpath(locks)]) != os.path.realpath(locks):
        raise ValueError("lock path escapes the locks directory: %s" % path)


def acquire(workdir: str, slug: str, number: int, log: Callable[[str], None]) -> Optional[int]:
    """The open descriptor holding the lock, or None at once when another process holds it."""
    path = lock_path(workdir, slug, number)
    ensure_private_dirs(path)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(descriptor)
        log("#%d is locked by another process: %s" % (number, path))
        return None
    log("#%d lock acquired: %s" % (number, path))
    return descriptor


def release(descriptor: int, number: int, path: str, log: Callable[[str], None]) -> None:
    os.close(descriptor)  # closing releases the lock
    log("#%d lock released: %s" % (number, path))


@contextlib.contextmanager
def held(workdir: str, slug: str, number: int, log: Callable[[str], None]) -> Iterator[bool]:
    """Yields whether the lock was taken; the lock is kept until the block ends, even by an exception."""
    descriptor = acquire(workdir, slug, number, log)
    try:
        yield descriptor is not None
    finally:
        if descriptor is not None:
            release(descriptor, number, lock_path(workdir, slug, number), log)


def pick_locked(stack: contextlib.ExitStack, workdir: str, slug: str, issues: List[Dict[str, Any]],
                log: Callable[[str], None]) -> Optional[Dict[str, Any]]:
    """The oldest Issue whose lock could be taken (held until `stack` closes), or None."""
    for issue in sorted(issues, key=lambda i: (i["created_at"], i["number"])):
        descriptor = acquire(workdir, slug, issue["number"], log)
        if descriptor is not None:
            stack.callback(release, descriptor, issue["number"], lock_path(workdir, slug, issue["number"]), log)
            return issue
    return None


def shared_dir(workdir: str, slug: str, name: str) -> str:
    """<workdir>/wt/<owner>__<repo>/<name>; the parent is shared like wt (setgid, sticky)."""
    parent = os.path.join(workdir, "wt", slug)
    os.makedirs(parent, exist_ok=True)
    if os.stat(parent).st_mode & 0o7777 != 0o3770:  # chmod only when needed: owner-only call
        os.chmod(parent, 0o3770)
    return os.path.join(parent, name)


def clone_lock_path(workdir: str, slug: str) -> str:
    """`<workdir>/locks/<owner>__<repo>/clone.lock`; nothing but the repository slug is in it."""
    if not SLUG.match(slug):
        raise ValueError("unsafe lock name: %r" % (slug,))
    return os.path.join(workdir, "locks", slug, "clone.lock")


@contextlib.contextmanager
def _repo_held(path: str, what: str, wait: float, slug: str, number: int,
               log: Callable[[str], None]) -> Iterator[None]:
    """Wait (up to `wait` seconds) for a per-repository flock at `path`; hold it for the block."""
    ensure_private_dirs(path)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    start = time.monotonic()
    try:
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() - start >= wait:
                    raise Blocked("Timed out after %d seconds waiting for the %s lock of %s (%s); "
                                  "another run is using it." % (wait, what, slug, path))
                time.sleep(CLONE_POLL)
        waited = time.monotonic() - start
        if waited > CLONE_LOG_AFTER:
            log("#%d waited %.1fs for the %s lock: %s" % (number, waited, what, path))
        yield
    finally:
        os.close(descriptor)  # closing releases the lock


@contextlib.contextmanager
def clone_held(workdir: str, slug: str, number: int, log: Callable[[str], None]) -> Iterator[None]:
    """Wait (up to CLONE_WAIT seconds) for the repository's clone lock; hold it for the block.

    The OS frees it on an exception or kill -9. Raises Blocked (before Claude starts) on timeout.
    """
    with _repo_held(clone_lock_path(workdir, slug), "clone", CLONE_WAIT, slug, number, log):
        yield


def push_lock_path(workdir: str, slug: str) -> str:
    """`<workdir>/locks/<owner>__<repo>/push.lock`; nothing but the repository slug is in it."""
    if not SLUG.match(slug):
        raise ValueError("unsafe lock name: %r" % (slug,))
    return os.path.join(workdir, "locks", slug, "push.lock")


@contextlib.contextmanager
def push_held(workdir: str, slug: str, number: int, log: Callable[[str], None]) -> Iterator[None]:
    """Wait (up to PUSH_WAIT seconds) for the repository's push lock; hold it for one `git push`."""
    with _repo_held(push_lock_path(workdir, slug), "push", PUSH_WAIT, slug, number, log):
        yield
