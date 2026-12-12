"""Host operations (ADR-0012 D2-D4): install / status / uninstall of what KAGARI owns on a host.

Owned things -> plan -> run -> receipt. The receipt is /var/lib/kagari-mvi/receipt.json: it is
outside /srv/kagari, so it survives a `--purge`-less uninstall of the directories and is never
mixed with the work and log directories that are kept. `root` and `run` can be replaced, so
the tests change no real host. Registering target repositories is in kagari_mvi_targets.py.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from typing import Callable, Dict, List, Optional, Sequence

import kagari_mvi_api as api
import kagari_mvi_consts as consts
import kagari_mvi_creds as creds
import kagari_mvi_service as service
import kagari_mvi_slots as slots_mod
import kagari_mvi_interval as interval_mod
import kagari_mvi_units as units
from kagari_mvi_exec import CommandError, Runner, subprocess_runner

GROUP, RUNNER, AGENT = "kagari", "kagari-runner", "kagari-agent"
SUDOERS = "/etc/sudoers.d/kagari-mvi"
SERVICE, TIMER = "/etc/systemd/system/kagari-mvi.service", "/etc/systemd/system/kagari-mvi.timer"
CHECKOUT, TARGETS, RECEIPT = "/opt/kagari/kumiki", "/etc/kagari-mvi/targets", "/var/lib/kagari-mvi/receipt.json"
SLOTS = "/etc/kagari-mvi/slots"  # N, the agents allowed at once on this host (#436 3a)
API_SERVICE, API_CONF = units.API_SERVICE, api.CONFIG  # the read-only API (#611)
UNIT_NAMES = {TIMER: "kagari-mvi.timer", API_SERVICE: "kagari-mvi-api.service"}  # disabled before removal
KUMIKI_URL = "https://github.com/upiscium/KUMIKI.git"
DIRS = {"/srv/kagari": 0o750, "/srv/kagari/wt": 0o3770, "/srv/kagari/repos": 0o700, "/srv/kagari/logs": 0o700}
IDS = (["group:" + GROUP, "user:" + RUNNER, "user:" + AGENT, "sudoers:" + SUDOERS]
       + ["dir:" + path for path in DIRS] + ["checkout:" + CHECKOUT, "unit:" + SERVICE, "unit:" + TIMER, "conf:" + SLOTS]
       + ["unit:" + API_SERVICE, "conf:" + API_CONF])
KEPT_KINDS = ("group", "user", "dir")  # kept by default (ADR-0012 D4)


def unit_texts(slots: int = 1, api_bind: str = api.DEFAULT_BIND, interval: int = interval_mod.DEFAULT) -> Dict[str, str]:
    cmd = "/usr/bin/python3 %s/components/kagari-mvi/kagari_mvi.py" % CHECKOUT
    loop = service.loop(cmd, TARGETS)  # work-once of all rows at once, then update/orientation/cleanup-once (#436 3c, #604, #612)
    return {
        SERVICE: ("[Unit]\nDescription=KAGARI MVI: work-once of every row at once, then update/orientation/cleanup-once in order\n"
                  "ConditionPathExists=%s\n\n[Service]\nType=oneshot\nUser=%s\nTimeoutStartSec=3h\n"
                  "ExecStart=/bin/sh -c '%s'\n" % (TARGETS, RUNNER, loop)),
        TIMER: interval_mod.timer_text(interval),
        SUDOERS: "%s ALL=(%s) NOPASSWD: ALL\n" % (RUNNER, AGENT),
        SLOTS: "%d\n" % slots, API_SERVICE: api.unit_text(cmd, RUNNER), API_CONF: api_bind + "\n",
    }


class Host:
    def __init__(self, root: str = "/", run: Runner = subprocess_runner, out: Callable[[str], None] = print,
                 kumiki_url: str = KUMIKI_URL, kumiki_ref: Optional[str] = None,
                 now: Callable[[], float] = time.time, slots: Optional[int] = None, api_bind: Optional[str] = None,
                 interval: Optional[int] = None) -> None:
        if kumiki_ref and kumiki_ref.startswith("-"):
            raise ValueError("the KUMIKI revision must not start with `-`: %s" % kumiki_ref)
        if slots is not None and not 1 <= slots <= consts.MAX_SLOTS:
            raise ValueError("--slots must be from 1 to %d: %r" % (consts.MAX_SLOTS, slots))
        interval_mod.check(interval)
        api.check_bind(api_bind)
        self.root, self.run, self.out, self.kumiki_url, self.now = root, run, out, kumiki_url, now
        self.asked_slots, self.asked_api, self.asked_interval = slots, api_bind, interval  # what the caller gave (reinstall passes them on to the new code)
        self.recorded_ref = self.load_ref()
        self.kumiki_ref, self.made_checkout = kumiki_ref or self.recorded_ref or "main", False  # reinstall keeps the pin unless told; it changes only when a checkout is made
        self.recorded_slots = interval_mod.recorded(self.receipt_value("slots"), consts.MAX_SLOTS)
        self.slots, self.made_slots = slots or self.recorded_slots or 1, False  # reinstall keeps the receipt's N unless told; it changes only when the file is made
        self.recorded_api = api.valid_bind(self.receipt_value("api_bind"))
        self.api_bind, self.made_api = api_bind or self.recorded_api or api.DEFAULT_BIND, False  # as for N (#611)
        self.recorded_interval = interval_mod.recorded(self.receipt_value("interval"))
        self.interval, self.made_interval = interval or self.recorded_interval or interval_mod.DEFAULT, False  # as for N (#645)
        self.texts = unit_texts(self.slots, self.api_bind, self.interval)

    def p(self, path: str) -> str:
        return os.path.join(self.root, path.lstrip("/"))

    def cwd_clear(self) -> bool:
        """False (and say why) inside the checkout; an unreadable (removed) working directory moves to `/`."""
        try:
            here = os.path.realpath(os.getcwd())
        except OSError:
            os.chdir("/")
            return True
        root = os.path.realpath(self.p(CHECKOUT))
        if here == root or here.startswith(root + os.sep):
            self.out("refused: the working directory %s is inside the checkout %s; nothing changed. "
                     "Run it from outside the checkout (for example `cd /`)" % (here, root))
            return False
        return True

    def ok(self, args: Sequence[str]) -> bool:
        try:
            self.run(list(args))
            return True
        except CommandError:
            return False

    def fingerprint(self, item: str) -> Optional[str]:
        """What the item is now (None = absent); the receipt stores the same string."""
        kind, target = item.split(":", 1)
        if kind in ("user", "group"):
            try:
                line = self.run(["getent", "passwd" if kind == "user" else "group", target]).strip()
            except CommandError:
                return None
            fields = line.split(":")  # passwd: name:x:uid:gid:..., group: name:x:gid:members
            if kind == "user" and len(fields) >= 4:
                return "uid %s gid %s" % (fields[2], fields[3])
            return "gid %s" % fields[2] if kind == "group" and len(fields) >= 3 else "present"
        path = self.p(target)
        if kind == "dir":
            return "mode %o" % (os.stat(path).st_mode & 0o7777) if os.path.isdir(path) else None
        if kind == "checkout":
            if not os.path.isdir(os.path.join(path, ".git")):
                return None
            try:
                rev = "rev " + self.run(["git", "-C", path, "rev-parse", "HEAD"]).strip()
                dirty = bool(self.run(["git", "-C", path, "status", "--porcelain"]).strip())
            except CommandError:  # e.g. `dubious ownership`: never read as clean, so never removed
                return "unreadable (git failed)"
            # An uncommitted edit or an untracked file is a change by hand: not "unchanged".
            return rev + " dirty" if dirty else rev
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as handle:
            return "sha256 " + hashlib.sha256(handle.read()).hexdigest()

    def write_file(self, target: str, mode: int) -> None:
        path = self.p(target)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp = path + ".new"  # sudoers.d ignores names with a dot, so a bad file is never live
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(self.texts[target])
        os.chmod(temp, mode)
        try:
            if target == SUDOERS:
                self.run(["visudo", "-cf", temp])
        except CommandError:
            os.remove(temp)
            raise
        os.replace(temp, path)

    def create(self, item: str) -> None:
        kind, target = item.split(":", 1)
        if kind == "group":
            self.run(["groupadd", target])
        elif kind == "user":
            self.run(["useradd", "--create-home", "--shell", "/bin/bash", "--groups", GROUP, target])
        elif kind == "dir":
            path, existed = self.p(target), os.path.isdir(self.p(target))
            if os.path.islink(path):
                raise ValueError("%s is a symbolic link: not followed; remove or adopt it by hand" % path)
            os.makedirs(path, exist_ok=True)
            done = False
            try:
                self.run(["chown", "%s:%s" % (RUNNER, GROUP), path])
                os.chmod(path, DIRS[target])  # last: chown may clear setgid
                done = True
            finally:
                if not done and not existed:  # half made, and made by this call: the next install makes it whole
                    try:
                        os.rmdir(path)
                    except Exception:  # noqa: BLE001 - keep the original error
                        pass
        elif kind == "checkout":
            path = self.p(target)
            if os.path.islink(path):
                raise ValueError("%s is a symbolic link: not followed; remove or adopt it by hand" % path)
            if self.conflict(target):
                # Never delete what this call did not make: a directory that is already there stays.
                raise ValueError("%s exists and is not an empty directory (no .git): remove or adopt it by hand" % path)
            existed = os.path.isdir(path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            done = False
            try:
                self.run(["git", "clone", "--", self.kumiki_url, path])
                self.run(["git", "-C", path, "checkout", "--detach", self.kumiki_ref])
                done = True
                self.made_checkout = True
            finally:
                if not done:  # a wrong revision must not stay behind
                    try:
                        self.clean_up_checkout(path, existed)
                    except Exception as error:  # noqa: BLE001 - never hide the original error
                        self.out("diagnostic: could not remove the half-made checkout %s: %s" % (path, error))
        else:
            self.write_file(target, 0o440 if kind == "sudoers" else 0o644)
            self.made_slots = self.made_slots or target == SLOTS
            self.made_api = self.made_api or target == API_CONF
            self.made_interval = self.made_interval or target == TIMER

    def conflict(self, target: str) -> bool:
        """True when something that is not an empty directory is where the checkout goes."""
        path = self.p(target)
        return os.path.lexists(path) and (os.path.islink(path) or not os.path.isdir(path) or bool(os.listdir(path)))

    def clean_up_checkout(self, path: str, existed: bool) -> None:
        if not existed:
            shutil.rmtree(path, ignore_errors=True)
        else:  # an empty directory before: keep the directory itself (owner, mode, mount), empty it
            for name in os.listdir(path):
                entry = os.path.join(path, name)
                if os.path.islink(entry) or not os.path.isdir(entry):
                    os.remove(entry)  # rmtree does nothing to a regular file
                else:
                    shutil.rmtree(entry, ignore_errors=True)
        if os.path.exists(path) and os.listdir(path):
            self.out("diagnostic: could not remove the half-made checkout %s" % path)

    def remove(self, item: str, purge: bool) -> None:
        kind, target = item.split(":", 1)
        if kind in ("dir", "checkout") and os.path.islink(self.p(target)):
            raise ValueError("%s is a symbolic link: not removed" % self.p(target))
        if kind == "user":
            self.run(["userdel", "--remove", target])
        elif kind == "group":
            self.run(["groupdel", target])
        elif kind in ("dir", "checkout"):
            shutil.rmtree(self.p(target))
        else:
            if target in UNIT_NAMES:
                self.run(["systemctl", "disable", "--now", UNIT_NAMES[target]])
            os.remove(self.p(target))
            if kind == "unit" and target == SERVICE:
                self.run(["systemctl", "daemon-reload"])

    def receipt_value(self, key: str) -> object:
        try:
            with open(self.p(RECEIPT), encoding="utf-8") as handle:
                return json.load(handle).get(key)
        except (OSError, ValueError, AttributeError):
            return None

    def load_ref(self) -> Optional[str]:
        ref = self.receipt_value("kumiki_ref")
        return ref if isinstance(ref, str) and ref and not ref.startswith("-") else None

    def load(self) -> Dict[str, str]:
        try:
            with open(self.p(RECEIPT), encoding="utf-8") as handle:
                return json.load(handle)["items"]
        except FileNotFoundError:
            return {}

    def save(self, items: Dict[str, str]) -> None:
        path = self.p(RECEIPT)
        if not items:  # nothing owned any more: the receipt goes too
            if os.path.exists(path):
                os.remove(path)
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            pinned = self.kumiki_ref if self.made_checkout or not self.recorded_ref else self.recorded_ref
            count = self.slots if self.made_slots or not self.recorded_slots else self.recorded_slots
            bind = self.api_bind if self.made_api or not self.recorded_api else self.recorded_api
            json.dump({"items": items, "kumiki_ref": pinned, "slots": count, "api_bind": bind,
                       "interval": interval_mod.kept(self.made_interval, self.interval, self.recorded_interval), "updated": int(self.now())}, handle, indent=2, sort_keys=True)

    def plan(self) -> List[str]:
        return [item for item in IDS if self.fingerprint(item) is None]

    def timer_to_enable(self, plan: List[str]) -> bool:
        """True when the units were just created, or exist but the timer is not enabled (a retry)."""
        if any(item in ("unit:" + SERVICE, "unit:" + TIMER) for item in plan):
            return True
        present = all(os.path.isfile(self.p(path)) for path in (SERVICE, TIMER))
        return present and not self.ok(["systemctl", "is-enabled", "kagari-mvi.timer"])

    def expected(self, item: str) -> Optional[str]:
        """What KAGARI would make (None = cannot tell offline: users, group, checkout need other rules)."""
        kind, target = item.split(":", 1)
        if kind == "dir":
            return "mode %o" % DIRS[target]
        if kind in ("sudoers", "unit", "conf"):
            return "sha256 " + hashlib.sha256(self.texts[target].encode("utf-8")).hexdigest()
        return None

    def owner_of(self, target: str) -> Optional[str]:
        try:
            return self.run(["stat", "-c", "%U:%G", self.p(target)]).strip()
        except CommandError:
            return None

    def origin_of(self, target: str) -> Optional[str]:
        try:
            return self.run(["git", "-C", self.p(target), "remote", "get-url", "origin"]).strip()
        except CommandError:
            return None

    def matches(self, item: str) -> bool:
        """True when the existing item is what install would have made (so it may be adopted).

        A user or a group is never adopted: a name cannot show who made it, and once it is in the
        receipt `uninstall --purge` would run `userdel --remove` on it (and on its home directory)."""
        kind, target = item.split(":", 1)
        now = self.fingerprint(item)
        if kind in ("user", "group") or now is None or now.startswith("unreadable") or os.path.islink(self.p(target)):
            return False
        if kind == "checkout":  # clean, and it is KUMIKI: uninstall removes the whole directory
            return not now.endswith(" dirty") and self.origin_of(target) == self.kumiki_url
        if kind == "dir" and self.owner_of(target) != "%s:%s" % (RUNNER, GROUP):
            return False
        return now == self.expected(item)

    def install(self, dry_run: bool = False, adopt: bool = False) -> int:
        if not self.cwd_clear(): return 1  # noqa: E701
        receipt, plan = self.load(), self.plan()
        for item in IDS:
            if item not in plan and item not in receipt:
                if adopt and self.matches(item):
                    self.out("adopt %s" % item if not dry_run else "  would adopt %s" % item)
                    if not dry_run:
                        receipt[item] = self.fingerprint(item) or ""
                        if item.startswith("checkout:") and not self.recorded_ref:
                            self.recorded_ref = receipt[item].split()[1]  # its real revision: repair restores that, not main
                        self.save(receipt)
                elif adopt and item.split(":", 1)[0] in ("user", "group"):
                    self.out("note: %s exists and is never adopted (--purge would delete it and its home); "
                             "remove it by hand if it is not wanted" % item)
                elif adopt:
                    self.out("diagnostic: %s differs from what KAGARI makes; not adopted, left as is" % item)
                else:
                    self.out("exists, not in the receipt (not adopted): %s" % item)
        enable, api_enable = self.timer_to_enable(plan), units.api_to_enable(self, plan)
        self.out("plan:" if plan or enable or api_enable else "plan: nothing to do")
        for item in plan:
            if item.startswith("checkout:") and self.conflict(item.split(":", 1)[1]):
                self.out("  conflict %s: exists and is not an empty directory (install stops here; "
                         "remove or adopt it by hand)" % item)
            else:
                self.out("  create %s" % item)
        if enable:
            self.out("  enable kagari-mvi.timer")
        if api_enable:
            self.out("  enable kagari-mvi-api.service")
        if dry_run:
            return 0
        for item in plan:
            self.create(item)
            receipt[item] = self.fingerprint(item) or ""
            self.save(receipt)  # at once: a failure later on must not lose what was created
        units.enable(self, enable, api_enable)
        if plan:
            self.out("installed %d item(s)" % len(plan))
        return 0

    def state(self, item: str, receipt: Dict[str, str]) -> str:
        now = self.fingerprint(item)
        if item not in receipt:
            return "absent" if now is None else "unrecorded"
        if now is None:
            return "missing"
        if now.startswith("unreadable"):  # never "ok", even if the receipt holds the same words
            return "unreadable"
        legacy = receipt[item] == "present" and item.split(":", 1)[0] in ("user", "group")  # before #508
        return "ok" if now == receipt[item] or legacy else "modified"

    def repair(self) -> int:
        """Restore what is missing or absent without `uninstall`; never touch what a person changed."""
        receipt, stuck = self.load(), 0
        if not self.cwd_clear(): return 1  # noqa: E701
        todo = []
        for item in IDS:
            state = self.state(item, receipt)
            if state in ("missing", "absent"):
                todo.append(item)
            elif state == "unrecorded" and item.split(":", 1)[0] in ("user", "group"):
                self.out("note: %s exists and is not in the receipt (users and groups are never adopted)" % item)
            elif state != "ok":
                stuck += 1
                why = {"modified": "was changed after install", "unrecorded": "is not in the receipt (try `install --adopt`)",
                       "unreadable": "could not be read (git failed)"}[state]
                self.out("diagnostic: %s %s; not restored. Check it, then fix it by hand or remove it and run repair" % (item, why))
        self.out("repair plan:" if todo else "repair: nothing is missing")
        for item in todo:
            self.out("  restore %s" % item)
        try:
            for item in todo:
                try:
                    self.create(item)
                except ValueError as error:  # a conflict is a diagnosis, not a reason to stop the others
                    stuck += 1
                    self.out("diagnostic: %s not restored: %s" % (item, error))
                    continue
                receipt[item] = self.fingerprint(item) or ""
                self.save(receipt)
            # not a timer (or the API service) that a person stopped: only what was made again here
            units.enable(self, any(item in ("unit:" + SERVICE, "unit:" + TIMER) for item in todo), "unit:" + API_SERVICE in todo)
        finally:
            self.save(receipt)
        if stuck:
            self.out("%d item(s) need your confirmation" % stuck)
        return 1 if stuck else 0

    def reinstall(self, args: Optional[Sequence[str]] = None) -> int:
        """`uninstall`, then the NEW checkout's own `install` in another process (kagari_mvi_update.py)."""
        import kagari_mvi_update as update
        given = (["--slots", str(self.asked_slots)] if self.asked_slots else []) + (["--api-bind", self.asked_api] if self.asked_api else [])
        given += ["--interval", str(self.asked_interval)] if self.asked_interval else []
        return update.reinstall(self, given if args is None else args)

    def service_busy(self) -> bool:
        try:
            state = self.run(["systemctl", "show", "-p", "ActiveState", "--value", "kagari-mvi.service"]).strip()
        except CommandError:
            return False
        return state in ("active", "activating", "deactivating", "reloading")

    def credentials(self) -> List[str]:
        return creds.credentials(self)

    def slots_now(self, receipt: Dict[str, str]) -> str:
        """The N in the file; a diagnostic is printed when it is not the one the receipt recorded."""
        notes: List[str] = []
        now = slots_mod.read_slots(self.p(SLOTS), notes.append)
        if notes:
            self.out("diagnostic: " + notes[0])
        elif self.recorded_slots and self.recorded_slots != now:
            self.out("diagnostic: %s holds %d but the receipt recorded %d" % (SLOTS, now, self.recorded_slots))
        return str(now)

    def status(self) -> int:
        import kagari_mvi_update as update
        receipt = self.load()
        for item in IDS:
            state = self.state(item, receipt)
            self.out("%-10s %s" % (state, item))
            note = update.unit_diagnostic(self, item, state)
            if note:
                self.out(note)
            if state == "unrecorded":
                self.out("diagnostic: %s %s" % (item, "matches what KAGARI makes: `install --adopt` records it"
                                                 if self.matches(item) else "differs from what KAGARI makes, or is a user / group: not adoptable"))
        try:
            with open(self.p(TARGETS), encoding="utf-8") as handle:
                listed = [fields for fields in (line.split() for line in handle) if fields and not fields[0].startswith("#")]
        except FileNotFoundError:
            listed = []
        for fields in listed:  # the list is edited by register / unregister
            self.out("target     %s (actor %s, workers %s)" % (fields[0], fields[1] if len(fields) > 1 else "-",
                                                             service.workers_of(fields) or "invalid: row not run"))
        if not listed:
            self.out("diagnostic: no target repository is registered (run `register OWNER/REPO`)")
        self.out("slots      N=%s" % self.slots_now(receipt))
        self.out("interval   %d min" % self.interval)
        self.out(api.status_line(self.p, self.run, lambda note: self.out("diagnostic: " + note)))
        for line in self.credentials():
            self.out("diagnostic: " + line)
        return 0

    def uninstall(self, purge: bool = False) -> int:
        if not self.cwd_clear(): return 1  # noqa: E701
        receipt = self.load()
        if purge:
            self.out("--purge: the users' home directories go too, so the Claude login of %s is deleted" % AGENT)
        done = False
        left: List[str] = []  # items that stay as they are: a directory with one of them inside stays too
        try:
            for item in reversed(IDS):
                kind, state = item.split(":", 1)[0], self.state(item, receipt)
                here = self.p(item.split(":", 1)[1])
                inside = [other for other in left if self.p(other.split(":", 1)[1]).startswith(here + os.sep)]
                if kind in ("dir", "checkout") and state != "missing" and os.path.islink(here):
                    left.append(item)
                    self.out("diagnostic: %s is a symbolic link; left as is" % item)
                elif state == "unrecorded":
                    left.append(item)
                    self.out("diagnostic: %s is not in the receipt; left as is" % item)
                elif state == "unreadable":
                    left.append(item)
                    self.out("diagnostic: %s could not be read (git failed); left as is" % item)
                elif state == "modified":
                    left.append(item)
                    self.out("diagnostic: %s was changed after install; left as is" % item)
                elif state == "ok" and inside:
                    left.append(item)
                    self.out("diagnostic: %s contains %s, which is left as is; not removed" % (item, inside[0]))
                elif state == "missing":
                    if item.split(":", 1)[1] in UNIT_NAMES:  # the file was removed by hand: the unit may still run
                        self.ok(["systemctl", "disable", "--now", UNIT_NAMES[item.split(":", 1)[1]]])
                    self.out("already gone: %s" % item)
                    del receipt[item]
                elif state == "ok" and kind in KEPT_KINDS and not purge:
                    self.out("kept: %s (use --purge to remove)" % item)
                elif state == "ok":
                    self.remove(item, purge)
                    del receipt[item]
                    self.out("removed: %s" % item)
            done = True
        finally:
            try:
                self.save(receipt)  # also after a failure: what is gone must not stay in the receipt
            except Exception as error:  # noqa: BLE001
                if done:
                    raise
                self.out("diagnostic: could not save the receipt: %s" % error)  # keep the original error
        return 0
