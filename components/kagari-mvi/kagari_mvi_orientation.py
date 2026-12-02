"""`orientation-once`: report where one repository stands, read-only (HDC R3, #477).

Reads labels, PR states, the kind in `blocked` comments, tags and the checklist of an explicitly named
plan Issue. It never writes to GitHub. From one `facts` dict it renders a Markdown report and a
JSON snapshot; the snapshot is an allow-list projection (nothing is copied by key from the input).
Runs on its own entry point, so a failure here never affects run-once, review-once or cleanup-once.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import tempfile
from typing import Any, Callable, Dict, List, Optional, Sequence

from kagari_mvi_classify import HUMAN_DECISION, OPERATIONAL, TECHNICAL, UNKNOWN
from kagari_mvi_exec import CommandError
from kagari_mvi_state import APPROVED, BLOCKED, IMPLEMENTED, REVIEWED, RUNNING, label_names

SCHEMA = "kagari.mvi.orientation/v2"
MAX_BYTES = 256 * 1024
DEFAULT_DIR = "/srv/kagari/orientation"
KINDS = (HUMAN_DECISION, OPERATIONAL, TECHNICAL, UNKNOWN)
ERRORS = ("github_api_failed", "invalid_response", "too_large")
STATES = ("blocked", "reviewed", "implemented", "running", "approved")  # strongest first
PR_STATES = ("draft", "ready", "merged", "closed")
BLOCKED_COMMENT = re.compile(r"^kagari-mvi: blocked \[([A-Z_]+)\]", re.M)
BRANCH = re.compile(r"^kagari/issue-(\d+)$")
RECENT_DAYS = 30
TAG_LIMIT = 5
CHILD_HEADING = re.compile(r"^###[ \t]+子 Issue[ \t]*$", re.M)
ANY_HEADING = re.compile(r"^#{1,6}[ \t]", re.M)
CHECK = re.compile(r"^\s*[-*] \[([ xX])\] ", re.M)
LABEL_STATE = {BLOCKED: "blocked", REVIEWED: "reviewed", IMPLEMENTED: "implemented",
               RUNNING: "running", APPROVED: "approved"}
WAITING = {"blocked": "human_action", "reviewed": "human_decision", "implemented": "agent",
           "running": "agent", "approved": "agent"}


class ObservationError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def issue_state(issue: Dict[str, Any]) -> Optional[str]:
    present = {LABEL_STATE[name] for name in label_names(issue) if name in LABEL_STATE}
    return next((state for state in STATES if state in present), None)


def blocked_kind(comments: Sequence[Dict[str, Any]]) -> Optional[str]:
    """The kind of the newest `blocked [KIND]` runner comment. Only the kind leaves the comment."""
    found = [m.group(1) for c in comments for m in BLOCKED_COMMENT.finditer(str(c.get("body") or ""))]
    return found[-1] if found and found[-1] in KINDS else None


def pr_state(pull: Dict[str, Any]) -> str:
    if pull.get("merged_at"):
        return "merged"
    if pull.get("state") == "closed":
        return "closed"
    return "draft" if pull.get("draft") else "ready"


def read_plan(source: Callable[[str], Any], numbers: Sequence[int]) -> Dict[str, Any]:
    """Phase meaning comes only from the named plan Issues' checklists; without them: UNKNOWN."""
    done = total = 0
    title: Optional[str] = None
    for number in numbers:
        found = source("/issues/%d" % number)
        if not isinstance(found, dict):
            raise ObservationError("invalid_response")
        title = title or str(found.get("title") or "") or None
        body = str(found.get("body") or "")
        start = CHILD_HEADING.search(body)
        if not start:  # no child-Issue section: never fall back to the whole body
            return {"status": "UNKNOWN", "sources": [], "title": None, "done": None, "total": None}
        rest = body[start.end():]
        end = ANY_HEADING.search(rest)
        marks = CHECK.findall(rest[:end.start()] if end else rest)
        done, total = done + sum(1 for m in marks if m != " "), total + len(marks)
    if not numbers or total == 0:
        return {"status": "UNKNOWN", "sources": [], "title": None, "done": None, "total": None}
    return {"status": "KNOWN", "sources": list(numbers), "title": title, "done": done, "total": total}


def parse_time(value: Any) -> datetime.datetime:
    return datetime.datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def newest_tags(worker: Any, tags: Sequence[Any]) -> Optional[List[str]]:
    """The newest TAG_LIMIT tags by the date of the commit each points at; None (UNKNOWN) if any is unreadable."""
    dated = []
    for tag in tags:
        try:
            found = worker.api("GET", worker.repo_path("/commits/%s" % tag["commit"]["sha"]))
            dated.append((parse_time(found["commit"]["committer"]["date"]), str(tag["name"])))
        except (CommandError, KeyError, TypeError, ValueError, AttributeError):
            return None
    return [name for _, name in sorted(dated, key=lambda d: d[0], reverse=True)[:TAG_LIMIT]]


def recent_prs(pulls: Sequence[Dict[str, Any]], stamp: str, days: int = RECENT_DAYS) -> Dict[str, Any]:
    """Open PRs and those merged/closed within `days`; the rest are only counted."""
    edge = parse_time(stamp) - datetime.timedelta(days=days)
    shown, omitted = [], 0
    for pull in sorted(pulls, key=lambda p: p["number"]):
        match = BRANCH.match(str((pull.get("head") or {}).get("ref") or ""))
        if not match:
            continue
        state = pr_state(pull)
        closed = pull.get("merged_at") or pull.get("closed_at")
        if state in ("draft", "ready") or (closed and parse_time(closed) >= edge):
            shown.append({"number": pull["number"], "issue": int(match.group(1)), "state": state})
        else:
            omitted += 1
    return {"recent": shown, "omitted": omitted}


def observe(worker: Any, plan_issues: Sequence[int], stamp: str) -> Dict[str, Any]:
    """GET-only reads. Anything unexpected raises ObservationError with a fixed code."""
    try:
        path = worker.repo_path
        issues = [i for i in worker.api_pages(path("/issues?state=open")) if "pull_request" not in i]
        pulls = worker.api_pages(path("/pulls?state=all"))
        tags = worker.api_pages(path("/tags"))
        rows = []
        for issue in sorted(issues, key=lambda i: i["number"]):
            state = issue_state(issue)
            if state:
                kind = blocked_kind(worker.api_pages(path("/issues/%d/comments" % issue["number"]))) \
                    if state == "blocked" else None
                rows.append({"number": issue["number"], "state": state, "blocked_kind": kind})
        prs = recent_prs(pulls, stamp)
        plan = read_plan(lambda suffix: worker.api("GET", path(suffix)), plan_issues)
    except ObservationError:
        raise
    except CommandError:
        raise ObservationError("github_api_failed")
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ObservationError("invalid_response")
    return {"repo": worker.repo, "plan": plan, "issues": rows, "prs": prs,
            "tags": newest_tags(worker, tags)}


def changes(previous: Optional[Dict[str, Any]], issues: Sequence[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """Per-Issue state change since the last good snapshot; None when there is none to compare."""
    if not previous or (previous.get("observation") or {}).get("status") != "ok":
        return None
    before = {i["number"]: i["state"] for i in previous.get("issues") or []}
    now = {i["number"]: i["state"] for i in issues}
    return [{"number": n, "from": before.get(n), "to": now.get(n)}
            for n in sorted(set(before) | set(now)) if before.get(n) != now.get(n)]


def next_steps(issues: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"waiting_for": WAITING[i["state"]], "issue": i["number"]} for i in issues]


def project(facts: Dict[str, Any], produced_at: str) -> Dict[str, Any]:
    """The snapshot. Every field is named here: new keys in `facts` are not carried over."""
    plan = facts["plan"]
    return {
        "schema": SCHEMA, "produced_at": produced_at,
        "observation": {"status": "ok", "error_code": None},
        "repo": facts["repo"],
        "plan": {"status": plan["status"], "sources": [int(n) for n in plan["sources"]],
                 "done": plan["done"], "total": plan["total"]},
        "issues": [{"number": int(i["number"]), "state": i["state"], "blocked_kind": i["blocked_kind"]}
                   for i in facts["issues"]],
        "prs": {"recent": [{"number": int(p["number"]), "issue": int(p["issue"]), "state": p["state"]}
                           for p in facts["prs"]["recent"]], "omitted": int(facts["prs"]["omitted"])},
        "tags": None if facts["tags"] is None else [str(t) for t in facts["tags"]],
        "changes": facts["changes"],
        "next": [{"waiting_for": n["waiting_for"], "issue": int(n["issue"])} for n in facts["next"]],
    }


def error_snapshot(repo: str, code: str, produced_at: str) -> Dict[str, Any]:
    return {"schema": SCHEMA, "produced_at": produced_at,
            "observation": {"status": "error", "error_code": code if code in ERRORS else "invalid_response"},
            "repo": repo, "plan": None, "issues": None, "prs": None, "tags": None, "changes": None,
            "next": None}


def render(facts: Dict[str, Any], produced_at: str) -> str:
    """Markdown from the same `facts` as the snapshot (the plan title is the only extra text)."""
    base = "https://github.com/%s" % facts["repo"]
    plan = facts["plan"]
    link = lambda n: "[#%d](%s/issues/%d)" % (n, base, n)  # noqa: E731
    lines = ["# Orientation: %s" % facts["repo"], "", "Produced at %s. Read-only; not a request for a decision."
             % produced_at, "", "## Purpose", plan["title"] or "UNKNOWN", "", "## Phase / milestone"]
    lines.append("UNKNOWN (no explicit plan source)" if plan["status"] == "UNKNOWN" else
                 "%d of %d checklist items done (%s)" % (plan["done"], plan["total"],
                                                         ", ".join(link(n) for n in plan["sources"])))
    counts = {s: sum(1 for i in facts["issues"] if i["state"] == s) for s in STATES}
    lines += ["", "## Where we are"] + ["- %s: %d" % (s, counts[s]) for s in STATES]
    prs = facts["prs"]
    lines += ["- PRs (open or within %d days): " % RECENT_DAYS
              + (", ".join("#%d %s" % (p["number"], p["state"]) for p in prs["recent"]) or "none"),
              "- older PRs not listed: %d" % prs["omitted"],
              "- tags (newest first): " + ("UNKNOWN" if facts["tags"] is None else ", ".join(facts["tags"]) or "none"),
              "", "## Changes since the last report"]
    ch = facts["changes"]
    lines += ["- no earlier report to compare"] if ch is None else \
        ["- %s: %s -> %s" % (link(c["number"]), c["from"], c["to"]) for c in ch] or ["- none"]
    stuck = [i for i in facts["issues"] if i["state"] == "blocked"]
    lines += ["", "## Stopped"] + ["- %s [%s]" % (link(i["number"]), i["blocked_kind"] or "null")
                                   for i in stuck] + ([] if stuck else ["- none"])
    rest = None if plan["status"] == "UNKNOWN" else plan["total"] - plan["done"]
    lines += ["", "## Remaining", "- plan items left: %s" % ("UNKNOWN" if rest is None else rest),
              "", "## Next"] + ["- %s: waiting for %s" % (link(n["issue"]), n["waiting_for"].replace("_", " "))
                                for n in facts["next"]] + ([] if facts["next"] else ["- nothing waiting"])
    return "\n".join(lines) + "\n"


def write_atomic(path: str, text: str) -> None:
    """Temporary file in the same directory, then rename: a reader never sees half a file."""
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".tmp-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def previous_snapshot(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) and data.get("schema") == SCHEMA else None
    except (OSError, ValueError):
        return None


def orientation_once(worker: Any, out_dir: str, plan_issues: Sequence[int] = (),
                     now: Optional[Callable[[], str]] = None) -> int:
    """0 on a written good snapshot; 1 otherwise (an error snapshot is written when it can be)."""
    stamp = (now or (lambda: datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))()
    stem = os.path.join(out_dir, "orientation-%s" % worker.slug)
    try:
        facts = observe(worker, plan_issues, stamp)
        facts["changes"] = changes(previous_snapshot(stem + ".json"), facts["issues"])
        facts["next"] = next_steps(facts["issues"])
        snapshot = json.dumps(project(facts, stamp), indent=2, sort_keys=True) + "\n"
        if len(snapshot.encode("utf-8")) > MAX_BYTES:
            raise ObservationError("too_large")
        report = render(facts, stamp)
    except ObservationError as error:
        worker.log("orientation failed: %s" % error.code)
        try:  # never leave an old good snapshot looking current
            write_atomic(stem + ".json", json.dumps(error_snapshot(worker.repo, error.code, stamp),
                                                    indent=2, sort_keys=True) + "\n")
        except OSError as failure:
            worker.log("orientation: could not write the error snapshot: %s" % failure)
        return 1
    try:
        write_atomic(stem + ".md", report)
        write_atomic(stem + ".json", snapshot)
    except OSError as error:
        worker.log("orientation: could not write: %s" % error)
        return 1
    return 0
