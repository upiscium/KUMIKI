"""The list of what KAGARI owns on a host: the one source of the imperative `install` and the NixOS module (#504).

ADR-0012 D2: users, group, directories and modes, sudoers, the units and /etc/kagari-mvi/*. The imperative
`install` (kagari_mvi_host.py) reads the constants and `texts`; `spec()` is the same list with placeholders
(@KUMIKI@, @PYTHON@, @SLOTS@, @INTERVAL@, @API_BIND@), written to owned.json (`python3 kagari_mvi_owned.py`),
which components/kagari-mvi/module.nix reads. A test keeps owned.json equal to `spec()` and to what `install` makes.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Dict

import kagari_mvi_api as api
import kagari_mvi_consts as consts
import kagari_mvi_interval as interval_mod
import kagari_mvi_secrets as secrets
import kagari_mvi_service as service
import kagari_mvi_units as units

GROUP, RUNNER, AGENT = "kagari", "kagari-runner", "kagari-agent"
SUDOERS = "/etc/sudoers.d/kagari-mvi"
SERVICE, TIMER = "/etc/systemd/system/kagari-mvi.service", "/etc/systemd/system/kagari-mvi.timer"
CHECKOUT, TARGETS = "/opt/kagari/kumiki", "/etc/kagari-mvi/targets"
SLOTS = "/etc/kagari-mvi/slots"  # N, the agents allowed at once on this host (#436 3a)
API_SERVICE, API_CONF = units.API_SERVICE, api.CONFIG  # the read-only API (#611)
MARKER = "/etc/kagari-mvi/nixos-module"  # made only by the NixOS module: the receipt is not used there
DIRS = {"/srv/kagari": 0o750, "/srv/kagari/wt": 0o3770, "/srv/kagari/repos": 0o700, "/srv/kagari/logs": 0o700}
# Secrets for tests (#437): only the NixOS module makes this directory; a human puts <owner>__<repo>.env in it.
SECRETS_DIR = {"path": secrets.DIR, "mode": "700", "owner": RUNNER, "group": RUNNER}
PYTHON = "/usr/bin/python3"
JSON_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "owned.json")
SENTINEL = 424242  # stands for the interval while the timer text is made


def texts(slots: object = 1, api_bind: str = api.DEFAULT_BIND, interval: int = interval_mod.DEFAULT,
          checkout: str = CHECKOUT, python: str = PYTHON) -> Dict[str, str]:
    cmd = "%s %s/components/kagari-mvi/kagari_mvi.py" % (python, checkout)
    loop = service.loop(cmd, TARGETS)  # work-once of all rows at once, then update/merge/orientation/cleanup-once (#436 3c, #604, #612, #697)
    return {
        SERVICE: ("[Unit]\nDescription=KAGARI MVI: work-once of every row at once, then update/merge/orientation/cleanup-once in order\n"
                  "ConditionPathExists=%s\n\n[Service]\nType=oneshot\nUser=%s\nTimeoutStartSec=3h\n"
                  "ExecStart=/bin/sh -c '%s'\n" % (TARGETS, RUNNER, loop)),
        TIMER: interval_mod.timer_text(interval),
        SUDOERS: "%s ALL=(%s) NOPASSWD: ALL\n" % (RUNNER, AGENT),
        SLOTS: "%s\n" % slots, API_SERVICE: api.unit_text(cmd, RUNNER), API_CONF: api_bind + "\n",
    }


def spec() -> dict:
    """The owned things with placeholders for what a host chooses; sorted and plain, so it is stable JSON."""
    made = texts("@SLOTS@", "@API_BIND@", SENTINEL, "@KUMIKI@", "@PYTHON@")
    made[TIMER] = made[TIMER].replace(str(SENTINEL), "@INTERVAL@")
    return {
        "group": GROUP,
        "users": [{"name": name, "shell": "/bin/bash", "extraGroups": [GROUP]} for name in (RUNNER, AGENT)],
        "dirs": [{"path": path, "mode": "%o" % mode, "owner": RUNNER, "group": GROUP} for path, mode in DIRS.items()],
        "secretsDir": SECRETS_DIR, "sudoers": made[SUDOERS],
        "units": {os.path.basename(SERVICE): {"text": made[SERVICE], "wantedBy": []},
                  os.path.basename(TIMER): {"text": made[TIMER], "wantedBy": ["timers.target"]},
                  os.path.basename(API_SERVICE): {"text": made[API_SERVICE], "wantedBy": ["multi-user.target"]}},
        "etc": {SLOTS.replace("/etc/", ""): made[SLOTS], API_CONF.replace("/etc/", ""): made[API_CONF]},
        "targets": TARGETS.replace("/etc/", ""), "marker": MARKER.replace("/etc/", ""),
        "limits": {"slotsMax": consts.MAX_SLOTS, "intervalMax": interval_mod.MAX,
                   "intervalDefault": interval_mod.DEFAULT, "apiBindDefault": api.DEFAULT_BIND},
    }


def dump() -> str:
    return json.dumps(spec(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def on_nixos(root: str = "/") -> bool:
    """True when the NixOS module made this host's configuration (its marker is there)."""
    return os.path.isfile(os.path.join(root, MARKER.lstrip("/")))


if __name__ == "__main__":  # regenerate owned.json after changing what is owned
    with open(JSON_FILE, "w", encoding="utf-8") as handle:
        handle.write(dump())
    sys.stdout.write("wrote %s\n" % JSON_FILE)
