"""Tell a new KAGARI PR which other open KAGARI PRs change the same files (#682, tracking #644).

Right after `run-once` creates the PR, the changed files of the new PR are compared with those of every other
open PR of `kagari/issue-*`, read in the runner's clone by `git diff --name-only base...head` (no API limit).
An overlap is a single comment on the new PR; no overlap writes nothing. Nothing waits and nothing stops:
a failed comparison is one log line, and the PR and the later stages go on.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

from kagari_mvi_exec import SAFE_GIT

FILE_LIMIT = 20  # files listed per PR; the rest is a count
BRANCH_PREFIX = "kagari/issue-"
GUIDE = ("先に作られた PR から merge してください。後の PR は、`update-once` が main に追従させます"
         "（競合すれば `blocked [HUMAN_DECISION]`）。")


def changed_files(worker: Any, clone: str, pr: Dict[str, Any]) -> List[str]:
    git = ["git", "-C", clone] + SAFE_GIT
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    for sha in (base, head):
        worker.run(git + ["fetch", "--no-tags", "origin", sha])
    out = worker.run(git + ["diff", "--no-ext-diff", "--name-only", "-z", "%s...%s" % (base, head)])
    return sorted(p for p in out.split("\0") if p)


def overlap_comment(overlaps: Dict[int, List[str]]) -> str:
    lines = ["kagari-mvi: ほかの open な KAGARI の PR と、変更ファイルが重なっています。", ""]
    for number in sorted(overlaps):
        files = overlaps[number]
        shown = "、".join("`%s`" % f for f in files[:FILE_LIMIT])
        more = "（ほか %d 件）" % (len(files) - FILE_LIMIT) if len(files) > FILE_LIMIT else ""
        lines.append("- #%d：%s%s" % (number, shown, more))
    return "\n".join(lines + ["", GUIDE])


def notify_overlap(worker: Any, workdir: str, pr: Dict[str, Any]) -> None:
    """Never raises: the comparison must not stop the PR or the stages after it."""
    try:
        clone = os.path.join(workdir, "repos", worker.slug)
        others = [p for p in worker.api_pages(worker.repo_path("/pulls?state=open"))
                  if p["number"] != pr["number"] and p["head"]["ref"].startswith(BRANCH_PREFIX)]
        if not others:
            return
        mine = set(changed_files(worker, clone, pr))
        overlaps = {}
        for other in others:
            same = sorted(mine.intersection(changed_files(worker, clone, other)))
            if same:
                overlaps[other["number"]] = same
        if overlaps:
            worker.comment(pr["number"], overlap_comment(overlaps))
    except Exception as error:  # noqa: BLE001 - by design
        reason = (getattr(error, "output", None) or str(error)).strip().splitlines()[-1:] or [""]
        worker.log("overlap check for PR #%s skipped: %s: %s" % (pr.get("number"), type(error).__name__, reason[0]))
