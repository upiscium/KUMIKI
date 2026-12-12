"""`reinstall` runs the rest of install with the NEW checkout's code (#598), and `status` checks unit text.

The running process is the OLD code: it knows neither the new unit text nor the new options. So it only
takes the checkout (it reads `--kumiki-ref` and nothing else), then runs
`python3 <new checkout>/components/kagari-mvi/kagari_mvi.py install <the arguments as given>`.
"""
from __future__ import annotations

import os
import shutil
from typing import List, Optional, Sequence, Tuple

import kagari_mvi_host as hostmod
import kagari_mvi_interval as interval
from kagari_mvi_exec import CommandError

SCRIPT = "components/kagari-mvi/kagari_mvi.py"


def split_args(args: Sequence[str]) -> Tuple[Optional[str], List[str]]:
    """(the --kumiki-ref value, the arguments unchanged): the old code does not interpret the others."""
    ref: Optional[str] = None
    for index, arg in enumerate(args):
        if arg == "--kumiki-ref" and index + 1 < len(args):
            ref = args[index + 1]
        elif arg.startswith("--kumiki-ref="):
            ref = arg.split("=", 1)[1]
    return ref, list(args)


def reinstall_cli(args: Sequence[str]) -> int:
    try:
        ref, passed = split_args(args)
        interval.check_args(passed)  # before anything is uninstalled
        return reinstall(hostmod.Host(kumiki_ref=ref), passed)
    except ValueError as error:
        print("kagari_mvi: %s" % error)
        return 2


def reinstall(host: "hostmod.Host", args: Sequence[str]) -> int:
    """uninstall, take the checkout, then let the checkout's own code do the rest of install."""
    if not host.cwd_clear():
        return 1
    if host.service_busy():
        host.out("refused: kagari-mvi.service is running; wait for it to finish (or stop it), then reinstall")
        return 1
    host.uninstall()
    item = "checkout:" + hostmod.CHECKOUT
    if host.fingerprint(item) is not None:
        host.out("diagnostic: %s is not in order after reinstall (changed by hand: left as is, not replaced); "
                 "stopped after uninstall. Check it, then run reinstall again" % item)
        return 1
    try:
        host.create(item)
    except (CommandError, ValueError, OSError) as error:
        host.out("diagnostic: could not get the new checkout (%s); stopped after uninstall, the receipt's "
                 "revision is unchanged" % (getattr(error, "output", "") or error))
        return 1
    receipt = host.load()
    receipt[item] = host.fingerprint(item) or ""
    host.save(receipt)  # the new code's install finds the checkout recorded, and makes the rest
    script = os.path.join(host.p(hostmod.CHECKOUT), SCRIPT)
    try:
        text = host.run(["python3", script, "install"] + list(args))
        if text:
            host.out(text.rstrip("\n"))
    except CommandError as error:
        host.out("diagnostic: the new checkout's install failed: %s" % (error.output.strip() or error))
        shutil.rmtree(host.p(hostmod.CHECKOUT), ignore_errors=True)
        host.made_checkout, receipt = False, host.load()
        receipt.pop(item, None)
        host.save(receipt)  # the revision stays the one the receipt had
        host.uninstall()
        host.out("stopped after uninstall; the receipt's revision is unchanged")
        return 1
    receipt = host.load()
    left = [each for each in hostmod.IDS if host.state(each, receipt) != "ok"
            and not (host.state(each, receipt) == "unrecorded" and each.split(":", 1)[0] in ("user", "group"))]
    for each in left:
        host.out("diagnostic: %s is not in order after reinstall (%s): check it by hand" % (each, host.state(each, receipt)))
    return 1 if left else 0


def unit_diagnostic(host: "hostmod.Host", item: str, state: str) -> Optional[str]:
    """For a unit the receipt calls ok: say when its text is not the installed version's template."""
    kind, target = item.split(":", 1)
    if kind != "unit" or state != "ok":
        return None
    with open(host.p(target), encoding="utf-8") as handle:
        if handle.read() == host.texts[target]:
            return None
    return ("diagnostic: %s matches the receipt but not the template of the installed version; "
            "run `reinstall` to make it again" % item)
