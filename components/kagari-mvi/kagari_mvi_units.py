"""Enabling the units that `install` and `repair` generate: the worker's timer and the read-only API service (#611).

Moved out of kagari_mvi_host.py to keep it within the line limit; `host` is a kagari_mvi_host.Host.
"""
from __future__ import annotations

import os
from typing import Any, List

API_UNIT = "kagari-mvi-api.service"
API_SERVICE = "/etc/systemd/system/" + API_UNIT


def api_to_enable(host: Any, plan: List[str]) -> bool:
    """True when the API unit is about to be made, or exists but is not enabled (a retry), as for the timer."""
    if "unit:" + API_SERVICE in plan:
        return True
    return os.path.isfile(host.p(API_SERVICE)) and not host.ok(["systemctl", "is-enabled", API_UNIT])


def enable(host: Any, timer: bool, api_service: bool) -> None:
    """daemon-reload once, then `enable --now` of what is asked (the API first); nothing when neither is asked."""
    if timer or api_service:
        host.run(["systemctl", "daemon-reload"])
    for name, wanted in ((API_UNIT, api_service), ("kagari-mvi.timer", timer)):  # a timer failure leaves the API on
        if wanted:
            host.run(["systemctl", "enable", "--now", name])
