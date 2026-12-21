"""A failed runner Draft PR left on an Issue that was approved again: close it and start over (#707)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from kagari_mvi_state import last_approval


def unmet(worker: Any, pr: Dict[str, Any], number: int, events: List[Dict[str, Any]]) -> List[str]:
    """The conditions the PR does not meet (empty: it is a failed runner Draft PR from before the approval)."""
    head = pr.get("head") or {}
    found = []
    if pr.get("draft") is not True:
        found.append("the PR is not a Draft")
    if ((head.get("repo") or {}).get("full_name") or "").lower() != worker.repo.lower():
        found.append("the PR head is not in %s" % worker.repo)
    me = (worker.api("GET", "user") or {}).get("login")
    if not me or (pr.get("user") or {}).get("login") != me:
        found.append("the PR author is not the runner")
    approved = last_approval(events).get("created_at") or ""
    if not approved or approved <= (pr.get("created_at") or ""):
        found.append("the last `kagari:approved` is not later than the PR creation")
    if found:
        return found  # the commits are read only when the rest holds
    commits = worker.api_pages(worker.repo_path("/pulls/%d/commits" % pr["number"]))
    title = "kagari-mvi: implement #%d" % number
    if len(commits) != 1:
        found.append("the PR has %d commits, not 1" % len(commits))
    elif ((commits[0].get("commit") or {}).get("message") or "").split("\n")[0] != title:
        found.append("the commit title is not `%s`" % title)
    elif commits[0].get("sha") != head.get("sha"):
        found.append("the commit is not the PR head")
    return found


def close_for_retry(worker: Any, pr: Dict[str, Any], number: int, events: List[Dict[str, Any]],
                    branch: str) -> Optional[str]:
    """None once the PR is closed (go on as if there were none); else the reason it stays (Blocked text)."""
    prefix = "PR #%d for `%s` already exists" % (pr["number"], branch)
    try:
        found = unmet(worker, pr, number, events)
        if found:
            return ("%s and was not closed for a retry: %s. Review it, or close it and delete the branch "
                    "to retry." % (prefix, "; ".join(found)))
        sha = pr["head"]["sha"]
        worker.comment(pr["number"], (
            "kagari-mvi: #%d was approved again, so this failed Draft PR is closed and the work starts over.\n\n"
            "Closed head: `%s`. To undo: recreate the branch `%s` from that SHA, then reopen this PR."
            % (number, sha, branch)))
        worker.api("PATCH", worker.repo_path("/pulls/%d" % pr["number"]), {"state": "closed"})
    except Exception as error:  # noqa: BLE001 - any failure leaves the PR as it was: blocked as before
        return "%s and could not be closed for a retry (%s: %s)." % (prefix, type(error).__name__, error)
    worker.log("closed the failed Draft PR #%d for a retry" % pr["number"])
    return None
