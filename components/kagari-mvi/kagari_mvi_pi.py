"""Implementing an Issue with Pi and the local model instead of Claude (#433, ADR-0010).

Only an Issue with a `### 実行役：pi` heading goes here; every other Issue falls through to Claude (`super()`).
Pi has no approval step: its own extensions, settings, instructions and MCP are all switched off, and the one
extension that is loaded asks the permission ledger before each tool call (kagari_mvi_pi_hook.py). Pi is the
version `/etc/kagari-mvi/pi` names (the NixOS module writes it); another version is never started.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from typing import Any, Dict, List, Optional, Tuple

import kagari_mvi_ledger as ledger
import kagari_mvi_tsumgi as tsumgi
from kagari_mvi_exec import AGENT_RULES, AGENT_TIMEOUT, Blocked, CommandError, bounded, new_mark
import kagari_mvi_consts as consts
from kagari_mvi_issue import executor
from kagari_mvi_parse import (CLAUDE_PURPOSE_BYTES, CLAUDE_PURPOSE_LINES, PURPOSE_BYTES, PURPOSE_LINES,
                              agent_outcome)

PI_INFO = "/etc/kagari-mvi/pi"  # line 1: absolute path of pi, line 2: its version
HERE = os.path.dirname(os.path.abspath(__file__))
EXTENSION = os.path.join(HERE, "kagari_mvi_pi_ext.mjs")
HOOK = os.path.join(HERE, "kagari_mvi_pi_hook.py")
PROVIDER = "tsumgi"
# Compaction must leave room below TSUMGI's input limit: the reserve is above the output limit, well below the window.
RESERVE_TOKENS, KEEP_RECENT_TOKENS = 16_384, 8_192
TOOLS = "read,bash,edit,write"
TOOLS_TOKENS = 1500  # rough size of Pi's four tool definitions (not measured; the real figure is logged by Pi)
# These switches must always be there: they stop Pi from reading anything the ledger does not know about.
SAFETY_FLAGS = ("--no-session", "-ne", "-na", "-nc", "-ns", "-np", "--no-mcp", "--offline")


def read_info(path: str = PI_INFO) -> Tuple[str, str]:
    """(executable, version) from the host's file; `Blocked` when it is missing or unusable."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = [line.strip() for line in handle.read().splitlines()]
    except OSError:
        raise Blocked("This Issue asks for Pi (`### 実行役：pi`), but `%s` does not exist: set "
                      "`services.kagari-mvi.piPackage` in the NixOS module." % path)
    if len(lines) < 2 or not os.path.isabs(lines[0]) or not lines[1]:
        raise Blocked("`%s` must hold the absolute path of pi on line 1 and its version on line 2." % path)
    return lines[0], lines[1]


def version_matches(output: str, expected: str) -> bool:
    return output.strip() == expected.strip() and bool(expected.strip())


def pi_argv(exe: str, extension: str, agent_dir: str, system_prompt: str, prompt: str) -> List[str]:
    # Pi 1.6.0 (nixpkgs) has no --agent-dir option ("Unknown option"): PI_CODING_AGENT_DIR gives the dir.
    return ["env", "PI_CODING_AGENT_DIR=" + agent_dir, exe, "--mode", "json", "--no-session", "-ne", "-e", extension,
            "-na", "-nc", "-ns", "-np", "--no-mcp", "--offline", "--tools", TOOLS,
            "--system-prompt", system_prompt, "--provider", PROVIDER, "--model", tsumgi.TSUMGI_MODEL, prompt]


def models_json() -> Dict[str, Any]:
    return {"providers": {PROVIDER: {"baseUrl": tsumgi.TSUMGI_URL, "api": "openai-completions", "apiKey": "none",
                                     "models": [{"id": tsumgi.TSUMGI_MODEL, "name": tsumgi.TSUMGI_MODEL,
                                                 "contextWindow": tsumgi.INPUT_TOKEN_LIMIT,
                                                 "maxTokens": tsumgi.MAX_OUTPUT_TOKENS}]}}}


def settings_json() -> Dict[str, Any]:
    return {"compaction": {"enabled": True, "reserveTokens": RESERVE_TOKENS, "keepRecentTokens": KEEP_RECENT_TOKENS}}


def message_text(message: Any) -> Optional[str]:
    """The text of an assistant message (a string, or a list of `{type: text}` parts); None for other roles."""
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text", "")) for part in content
                       if isinstance(part, dict) and part.get("type") == "text")
    return ""


def read_events(output: str) -> Tuple[bool, bool, str]:
    """(settled, broken, last assistant text) from `--mode json`. Its exit code is 0 even on failure, so only
    the events count: `agent_settled` must arrive, and every line must be JSON."""
    settled = broken = False
    text = ""
    for line in output.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            broken = True
            continue
        if not isinstance(event, dict):
            broken = True
            continue
        settled = settled or event.get("type") == "agent_settled"
        for message in [event.get("message")] + list(event.get("messages") or []):
            found = message_text(message)
            if found is not None:
                text = found
    return settled, broken, text


def pi_outcome(output: str, failed: bool, limits: Tuple[int, int]) -> Dict[str, Any]:
    """The same outcome dict as Claude's. Without `agent_settled`, or with a broken line, the run is an error
    (never `completed`); without a `status:` line the status is `(none)`."""
    settled, broken, text = read_events(output)
    errored = failed or broken or not settled
    result = json.dumps({"type": "result", "is_error": errored, "result": text})
    outcome = agent_outcome(result, errored, limits)
    outcome["settled"], outcome["broken"] = settled, broken
    if errored and not text:
        outcome["detail"] = ("Pi did not finish (no `agent_settled` event)" if not settled else "Pi's output is not JSON")
    return outcome


class PiSteps:
    """Mixin in front of AgentSteps: `run_agent` goes to Pi for a `### 実行役：pi` Issue."""
    pi_info_path = PI_INFO

    def run_agent(self, workdir: str, worktree: str, issue: Dict[str, Any], test: str) -> Dict[str, Any]:
        if executor(issue.get("body")) != "pi":
            return super().run_agent(workdir, worktree, issue, test)  # type: ignore[misc]
        number = issue["number"]
        exe, version = read_info(self.pi_info_path)
        shown = self.run(self.as_agent(worktree, [exe, "--version"], new_mark(self.slug, number, "pi-version")),  # type: ignore[attr-defined]
                         timeout=consts.HELP_TIMEOUT_SECONDS)
        if not version_matches(shown, version):
            raise Blocked("`pi --version` printed `%s`, not the pinned `%s` (from `%s`). Pi is not started."
                          % (shown.strip()[:80], version, self.pi_info_path))
        grants, audit = worktree + ".grants.json", worktree + ".audit.jsonl"
        guard_dir, agent_dir = worktree + ".pi-guard", worktree + ".pi-agent"
        self.write_grants(grants, audit, number, issue.get("body"), worktree)  # type: ignore[attr-defined]
        try:
            system = AGENT_RULES.format(test=test)
            self.write_guard_dir(guard_dir, system, grants, audit, worktree)
            self.write_agent_dir(agent_dir)
            prompt = "Issue #%d: %s\n\n%s\n" % (number, issue["title"], issue.get("body") or "")
            outcome = self.launch_pi(workdir, worktree, number, pi_argv(
                exe, os.path.join(guard_dir, "kagari-guard.mjs"), agent_dir, os.path.join(guard_dir, "SYSTEM.md"), prompt),
                audit, system + prompt)
        finally:
            for path in (grants, audit):
                if os.path.lexists(path):
                    os.remove(path)
            self.remove_agent_dir(guard_dir)
            self.remove_agent_dir(agent_dir)
        return outcome

    def write_guard_dir(self, guard_dir: str, system: str, grants: str, audit: str, worktree: str) -> None:
        """The read-only home of the extension and `SYSTEM.md` (kagari-agent can read them, not change them)."""
        self.remove_agent_dir(guard_dir)
        os.makedirs(guard_dir, mode=0o755)
        with open(EXTENSION, encoding="utf-8") as handle:
            template = handle.read()
        config = {"python": sys.executable or "python3", "hook": HOOK, "grants": grants, "audit": audit,
                  "worktree": worktree}
        files = {"kagari-guard.mjs": template.replace("@CONFIG@", json.dumps(config)), "SYSTEM.md": system}
        for name, text in files.items():
            with open(os.path.join(guard_dir, name), "w", encoding="utf-8") as handle:
                handle.write(text)
            os.chmod(os.path.join(guard_dir, name), 0o444)
        os.chmod(guard_dir, 0o555)

    def write_agent_dir(self, agent_dir: str) -> None:
        """`PI_CODING_AGENT_DIR`: Pi writes its lock, auth and model store here, so the group (kagari-agent) can
        write. Like /srv/kagari/wt (setgid), the group comes from the parent; the owner is the runner."""
        self.remove_agent_dir(agent_dir)
        os.makedirs(agent_dir, mode=0o770)
        # makedirs' mode is cut by umask. Keep the setgid bit the dir inherits from the shared parent: a plain 0o770
        # drops it, and the files below then get the runner's own group, which kagari-agent cannot read (EACCES).
        os.chmod(agent_dir, 0o770 | (os.stat(agent_dir).st_mode & stat.S_ISGID))
        group = os.stat(agent_dir).st_gid
        for name, data in (("models.json", models_json()), ("settings.json", settings_json())):
            path = os.path.join(agent_dir, name)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(data, indent=2))
            os.chmod(path, 0o660)
            if os.stat(path).st_gid != group:  # the dir's group (kagari), whatever setgid did
                os.chown(path, -1, group)

    @staticmethod
    def remove_agent_dir(agent_dir: str) -> None:
        if os.path.lexists(agent_dir):
            os.chmod(agent_dir, 0o755)
            shutil.rmtree(agent_dir)

    def launch_pi(self, workdir: str, worktree: str, number: int, argv: List[str], audit: str,
                  sent: str) -> Dict[str, Any]:
        failed = False
        try:
            output = self.run(self.as_agent(worktree, bounded(AGENT_TIMEOUT) + argv,  # type: ignore[attr-defined]
                                            new_mark(self.slug, number, "agent")), timeout=AGENT_TIMEOUT + consts.OUTER_GRACE_SECONDS)  # type: ignore[attr-defined]
        except CommandError as error:
            output, failed = error.output, True
        logs = os.path.join(workdir, "logs", self.slug)  # type: ignore[attr-defined]
        os.makedirs(logs, mode=0o700, exist_ok=True)
        with open(os.path.join(logs, "issue-%d-pi.jsonl" % number), "w", encoding="utf-8") as handle:
            handle.write(output)
        outcome = pi_outcome(output, failed, (CLAUDE_PURPOSE_BYTES, CLAUDE_PURPOSE_LINES)
                             if self.reviewer == "claude" else (PURPOSE_BYTES, PURPOSE_LINES))  # type: ignore[attr-defined]
        records = ledger.read_audit(audit)
        self.denied = outcome["denied_ops"] = ledger.denied_operations(records, [])  # type: ignore[attr-defined]
        outcome["ledger_allowed"] = self.used = [r for r in records if r.get("decision") == "allow"]  # type: ignore[attr-defined]
        outcome["denials"] = len([r for r in records if r.get("decision") == "deny"])
        outcome["start_tokens"] = tsumgi.estimate_tokens(sent) + TOOLS_TOKENS  # logged: how much of the limit is left
        return outcome

