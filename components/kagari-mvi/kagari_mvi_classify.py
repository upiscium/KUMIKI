"""Why the worker stopped: four kinds and the next step for a human (HDC R1, #475). Pure."""
from __future__ import annotations

import re
from typing import Optional, Tuple

from kagari_mvi_exec import Blocked
from kagari_mvi_oracle import TOO_LARGE
from kagari_mvi_secrets import FILE_PROBLEM, NAMES_PROBLEM
from kagari_mvi_update_pr import CONFLICT, TEST_FAILS

HUMAN_DECISION, OPERATIONAL, TECHNICAL, UNKNOWN = "HUMAN_DECISION", "OPERATIONAL", "TECHNICAL", "UNKNOWN"

FIX = ("Fix the Issue or the repository as described, then remove kagari:blocked "
       "(and re-add kagari:approved if the Issue body changed).")
STEPS = {
    "auth": "Log in again as kagari-agent, then remove kagari:blocked.",
    "pr": "Review the PR, or close it and delete the branch, then remove kagari:blocked.",
    "test": "See the PR comment; fix the Issue or the code, then remove kagari:blocked.",
    "temp": ("Usually temporary (GitHub or the network). Wait, then remove kagari:blocked. "
             "If a branch was already pushed without a PR, delete it first."),
    "unknown": ("The effect is unclear. Compare GitHub and the branch with the work directory, "
                "then decide; do not just retry."),
    "decide": "Decide what the agent asked (see the reason), then remove kagari:blocked.",
    "push": ("The remote branch differs from the local one. Compare them, delete or fix the remote branch "
             "by hand (the worker never force-pushes), then remove kagari:blocked."),
    "conflict": ("競合を解消するか、PR を閉じてブランチを消し、Issue を作り直す"
                 "（`kagari:blocked` を外して承認し直す）。"),
    "merged-test": ("The PR branch was not changed. Update the branch by hand and fix the failure, or close the PR "
                    "and delete the branch, then remove kagari:blocked."),
    "secrets": ("Put the secrets file in place as the reason says (path, owner, mode, names), "
                "then remove kagari:blocked."),
    "oracle": ("Make `.kumiki/oracle/` on the default branch smaller (a human decides what to cut), "
               "then remove kagari:blocked."),
    "test-pr": ("See the PR comment; fix the Issue or the code, remove kagari:blocked, then re-add "
                "kagari:approved (the runner closes the Draft PR and starts over)."),
    "decide-pr": ("Decide what the agent asked (see the reason), remove kagari:blocked, then re-add "
                  "kagari:approved (the runner closes the Draft PR and starts over)."),
    "env-pr": ("Fix the environment, credentials or external service the agent named, remove kagari:blocked, "
               "then re-add kagari:approved (the runner closes the Draft PR and starts over)."),
    "env": "Fix the environment, credentials or external service the agent named, then remove kagari:blocked.",
}
# Blocked messages of the push stage (kagari_mvi_push.py builds them from these).
PUSH_DIFFERS = "Push failed and the remote branch exists at a different commit"
PUSH_OPERATIONAL = ("Push failed again", "Push failed and the remote branch could not be checked")
TEMPORARY = ("Internal Server Error", "Bad Gateway", "Service Unavailable", "Gateway Timeout", "HTTP 502",
             "HTTP 503", "HTTP 504", "Could not resolve host", "Connection reset", "Connection timed out",
             "timed out", "rate limit", "remote rejected", "unexpected end of JSON input")
BEFORE_START = ("No `labeled` event", "not in the allow list", "was edited after", "no test command",
                "placement sections", "not one-line bullets", "settings.local.json",
                "touch files that need a human decision", "declared `edit` directory",
                "Issue body has no", "decision sections", NAMES_PROBLEM)
AGENT = re.compile(r"status(?::|\s+is)\s*`?BLOCKED(?::\s*(HUMAN_DECISION|OPERATIONAL):)?", re.I)


def classify(stage: str, error: Optional[BaseException], text: str = "") -> Tuple[str, str]:
    """(kind, next_step). `text` is the message or output; `stage` is "start" before the run began."""
    message = "\n".join(part for part in (str(error) if error is not None else "",
                                          getattr(error, "output", ""), text or "") if part)
    if error is None or isinstance(error, Blocked):
        if message.startswith("Claude Code failed to authenticate"):
            return OPERATIONAL, STEPS["auth"]
        if message.startswith("Could not create the declared `edit` directory"):
            return OPERATIONAL, STEPS["env"]
        if message.startswith(FILE_PROBLEM):
            return OPERATIONAL, STEPS["secrets"]
        if message.startswith("Timed out after") and ("clone lock" in message or "push lock" in message):
            return OPERATIONAL, STEPS["temp"]
        if message.startswith(TOO_LARGE):
            return OPERATIONAL, STEPS["oracle"]
        if message.startswith(CONFLICT):
            return HUMAN_DECISION, STEPS["conflict"]
        if message.startswith(TEST_FAILS):
            return TECHNICAL, STEPS["merged-test"]
        if message.startswith(PUSH_DIFFERS):
            return HUMAN_DECISION, STEPS["push"]
        if message.startswith(PUSH_OPERATIONAL):
            return OPERATIONAL, STEPS["temp"]
        agent, pr = AGENT.search(message), "-pr" if re.match(r"Draft PR #\d+ was created", message) else ""
        if agent and agent.group(1):
            return (HUMAN_DECISION, STEPS["decide" + pr]) if agent.group(1).upper() == HUMAN_DECISION \
                else (OPERATIONAL, STEPS["env" + pr])
        if agent:
            return TECHNICAL, STEPS["test" + pr]
        if re.search(r"PR #\d+ for .* already exists", message):
            return HUMAN_DECISION, STEPS["pr"]
        if "Draft PR #" in message and "exit code is" in message:
            return TECHNICAL, STEPS["test-pr"]
        if stage == "start" or any(key in message for key in BEFORE_START):
            return HUMAN_DECISION, FIX
        return UNKNOWN, STEPS["unknown"]
    if any(word.lower() in message.lower() for word in TEMPORARY):
        return OPERATIONAL, STEPS["temp"]
    return UNKNOWN, STEPS["unknown"]
