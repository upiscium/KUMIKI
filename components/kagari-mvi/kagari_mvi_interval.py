"""The timer's `OnUnitInactiveSec` (#645): a per-host value like the slots' N, recorded in the receipt.

Moved out of kagari_mvi_host.py to keep it within the line limit. The default stays 10 minutes.
"""
from __future__ import annotations

from typing import Optional, Sequence

DEFAULT, MAX = 10, 60  # minutes


def check(value: Optional[int]) -> None:
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX):
        raise ValueError("--interval must be an integer from 1 to %d (minutes): %r" % (MAX, value))


def recorded(value: object, top: int = MAX) -> Optional[int]:
    """The receipt's value when it is a valid one (1 to `top`), else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= top else None


def check_args(args: Sequence[str]) -> None:
    """Before reinstall changes anything: the old code does not parse the options, so look at --interval here."""
    for index, arg in enumerate(args):
        text = arg.split("=", 1)[1] if arg.startswith("--interval=") else (args[index + 1] if arg == "--interval" and index + 1 < len(args) else None)
        if arg == "--interval" and text is None:
            raise ValueError("--interval needs a value")
        if text is not None:
            check(int(text) if text.isascii() and text.isdigit() else text)  # type: ignore[arg-type]


def timer_text(minutes: int) -> str:
    return ("[Unit]\nDescription=KAGARI MVI timer\n\n[Timer]\nOnBootSec=5min\n"
            "OnUnitInactiveSec=%dmin\n\n[Install]\nWantedBy=timers.target\n" % minutes)


def kept(made: bool, now: int, was: Optional[int]) -> int:
    """The receipt's value changes only when the timer is made here."""
    return now if made or not was else was
