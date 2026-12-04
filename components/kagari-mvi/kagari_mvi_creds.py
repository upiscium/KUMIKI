"""Credential diagnostics for `status` (split out of kagari_mvi_host.py): nothing here is installed."""
from __future__ import annotations

import json
import time
from typing import Any, List

import kagari_mvi_consts as consts
from kagari_mvi_exec import CommandError

RUNNER, AGENT = "kagari-runner", "kagari-agent"


def credentials(self: Any) -> List[str]:
    found = []
    if not self.ok(["gh", "--version"]):
        found.append("gh command: not found (install it by hand; not installed)")
    elif not self.ok(["sudo", "-n", "-u", RUNNER, "-H", "gh", "auth", "status"]):
        found.append("GitHub credential for %s: not set (log in by hand; not installed)" % RUNNER)
    try:
        helped = self.run(["sudo", "-n", "-u", AGENT, "-H", "--", "sh", "-lc", "claude --help"], timeout=consts.HELP_TIMEOUT_SECONDS)
        if "--restricted" not in helped:
            found.append("Claude Code for %s: no --restricted option (update it by hand; not updated)" % AGENT)
    except CommandError:
        found.append("Claude Code for %s: cannot run `claude --help` (install it by hand; not installed)" % AGENT)
    path = self.p("/home/%s/.claude/.credentials.json" % AGENT)
    try:
        with open(path, encoding="utf-8") as handle:
            oauth = json.load(handle)["claudeAiOauth"]
        # The login ends with the refresh token; the access token is renewed by itself.
        if "refreshTokenExpiresAt" not in oauth:
            access = float(oauth["expiresAt"]) / consts.MS_PER_SECOND
            found.append("Claude login for %s: expiry unknown (access token expiry %s UTC is not the login expiry; it is renewed by itself)"
                         % (AGENT, time.strftime("%Y-%m-%d %H:%M", time.gmtime(access))))
            return found
        expires = float(oauth["refreshTokenExpiresAt"]) / consts.MS_PER_SECOND
        left = expires - self.now()
        if left < 0:
            found.append("Claude login for %s: expired (log in again by hand)" % AGENT)
        elif left < consts.LOGIN_WARN_DAYS * consts.SECONDS_PER_DAY:
            found.append("warning: Claude login for %s: expires in %d days (log in again by hand)" % (AGENT, int(left // consts.SECONDS_PER_DAY)))
        else:
            found.append("Claude login for %s: valid until %s UTC" % (AGENT, time.strftime("%Y-%m-%d %H:%M", time.gmtime(expires))))
    except (OSError, ValueError, KeyError, TypeError):
        found.append("Claude login for %s: not set (log in by hand; not installed)" % AGENT)
    return found
