"""The `push` stage (#596): push under the repository's push lock; on failure, check the remote first.

A failed `git push` may or may not have made the branch. So before retrying, ask the remote with
`git ls-remote`: branch absent -> retry once; same tip -> the push had arrived; different tip -> a
human decides (no force push). Never more than one retry. Logs hold the Issue number and branch only.
"""
from __future__ import annotations

import time
from typing import Any

from kagari_mvi_exec import SAFE_GIT, Blocked, CommandError
from kagari_mvi_lock import push_held
from kagari_mvi_parse import tail

PUSH_RETRY_WAIT = 2.0  # seconds to wait before the one retry
PUSH_RETRIES = 1  # the retry is made at most this many times


def remote_tip(worker: Any, clone: str, ref: str) -> str:
    """The remote's commit of `ref`, or "" when the remote has no such branch."""
    out = worker.run(["git", "-C", clone] + SAFE_GIT + ["ls-remote", "--heads", "origin", ref]) or ""
    for line in out.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[1] == ref:
            return fields[0]
    return ""


def push_branch(worker: Any, workdir: str, clone: str, number: int) -> None:
    ref = "refs/heads/kagari/issue-%d" % number
    command = ["git", "-C", clone] + SAFE_GIT + ["push", "origin", ref]

    def push() -> None:
        with push_held(workdir, worker.slug, number, worker.log):
            worker.run(command)

    try:
        push()
        return
    except CommandError as first:
        failure = first
    for _ in range(PUSH_RETRIES):
        try:
            tip = remote_tip(worker, clone, ref)
        except CommandError as check:
            raise Blocked("Push failed and the remote branch could not be checked (ls-remote: %s); not "
                          "retrying. First failure: %s" % (tail(check.output), tail(failure.output))) from check
        if tip:
            local = (worker.run(["git", "-C", clone] + SAFE_GIT + ["rev-parse", ref]) or "").strip()
            if tip == local:
                worker.log("#%d push reported failure but %s is on the remote at the local tip; "
                           "treating it as pushed" % (number, ref))
                return
            raise Blocked("Push failed and the remote branch exists at a different commit (remote %s, "
                          "local %s); not retrying, not force-pushing. First failure: %s"
                          % (tip[:12], local[:12], tail(failure.output)))
        worker.log("#%d push failed; %s is not on the remote; retrying once in %gs"
                   % (number, ref, PUSH_RETRY_WAIT))
        time.sleep(PUSH_RETRY_WAIT)
        try:
            push()
            return
        except CommandError as second:
            raise Blocked("Push failed again after one retry. First failure: %s\nRetry failure: %s"
                          % (tail(failure.output), tail(second.output))) from second
