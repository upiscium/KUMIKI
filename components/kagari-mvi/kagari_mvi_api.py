"""`api-serve`: a read-only HTTP API of what KAGARI knows (ADR-0014 D1-D4, stage 1; #611).

OS facts (processes, file times, slot locks, systemd) and the Orientation snapshots -> a read-only observation ->
JSON over the standard library's HTTP server. Only GET and HEAD; every other method is 405. Only the fixed paths
below are served (never an arbitrary file). The process writes no file, runs nothing as the agent user but the
read-only SCAN_SCRIPT, and never talks to GitHub. Every response is an allow-list projection: no token, comment
text, absolute path or run token (the random part of KAGARI_RUN) is copied out.
"""
from __future__ import annotations

import datetime
import errno
import fcntl
import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import kagari_mvi_orientation as orientation
import kagari_mvi_slots as slots
from kagari_mvi_exec import TEST_TIMEOUT, CommandError, Runner, subprocess_runner

CONFIG = "/etc/kagari-mvi/api"  # one line, HOST:PORT
TARGETS = "/etc/kagari-mvi/targets"
WORKDIR = "/srv/kagari"
DEFAULT_HOST, DEFAULT_PORT = "127.0.0.1", 30003
DEFAULT_BIND = "%s:%d" % (DEFAULT_HOST, DEFAULT_PORT)
STATUS_SCHEMA = "kagari.mvi.status/v1"
INDEX_SCHEMA = "kagari.mvi.orientation-index/v1"
MAX_RESPONSE_BYTES = 512 * 1024  # a larger answer is replaced by a 500 `too_large`
SCAN_TIMEOUT_SECONDS = 20
STATUS_CACHE_SECONDS = 3  # one observation (scan + systemctl) is shared by every request this long (#618)
CONNECTION_TIMEOUT_SECONDS = 10  # a connection that sends nothing this long is closed (#618)
STUCK_AGENT_SECONDS = 20 * 60  # starting points of `suspected_stuck` (#611); never read as "stopped"
STUCK_TEST_SECONDS = TEST_TIMEOUT
STUCK_REVIEW_SECONDS = 10 * 60
STUCK_SECONDS = {"agent": STUCK_AGENT_SECONDS, "test": STUCK_TEST_SECONDS, "review": STUCK_REVIEW_SECONDS}
ERRORS = ("process_scan_failed", "invalid_scan_output", "slots_unreadable")
UNITS = {"service": ("kagari-mvi.service", "StateChangeTimestamp", "since"),
         "timer": ("kagari-mvi.timer", "NextElapseUSecMonotonic", "next")}
TIMER_REALTIME = "NextElapseUSecRealtime"  # empty for OnBootSec/OnUnitInactiveSec; read beside the monotonic (#619)
AGENT = "kagari-agent"
SCAN_PREFIX = ("sudo", "-n", "-u", AGENT, "-H", "--")
OWNER, REPO_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", r"[A-Za-z0-9._-]+"
NAME = re.compile(r"(%s)__(%s)" % (OWNER, REPO_NAME))  # <owner>__<repo>, the slug of a target
MARK = re.compile(r"(%s)__(%s):([0-9]{1,9}):(agent|test|review):[0-9a-f]+" % (OWNER, REPO_NAME))
SCAN_LINE = re.compile(r"([0-9]+) (\S+) ([0-9]+) ([0-9]+) ([0-9]+)")
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
SYSTEMD_TIME = re.compile(r"[A-Z][a-z]{2} ([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2})(?: ([A-Za-z0-9+_-]{1,8}))?")
UNIT_STATE = re.compile(r"[a-z-]{1,20}")
SPAN_PART = re.compile(r"([0-9]{1,12}(?:\.[0-9]{1,9})?)(y|month|w|d|h|min|s|ms|us)")  # systemd's format_timespan
SPAN_SECONDS = {"y": 31557600, "month": 2629800, "w": 604800, "d": 86400, "h": 3600, "min": 60, "s": 1,
                "ms": 1e-3, "us": 1e-6}

# Runs as the agent user and only reads /proc: for each of its own processes whose environment holds KAGARI_RUN,
# one line `<pid> <mark> <start, epoch seconds> <CPU, utime+stime jiffies> <I/O, rchar+wchar bytes>` (#621). A CPU or
# I/O value that cannot be read is 0 (the line stays). No argument is taken (no mark is passed in); nothing is stopped.
SCAN_SCRIPT = r'''me=$(id -u); btime=$(awk '/^btime /{print $2}' /proc/stat); tck=$(getconf CLK_TCK)
case $btime$tck in ''|*[!0-9]*) exit 1 ;; esac
num() { case $1 in ''|*[!0-9]*) echo 0 ;; *) echo "$1" ;; esac; }
for d in /proc/[0-9]*; do
  [ "$d" = "/proc/$$" ] && continue
  [ "$(stat -c %u "$d" 2>/dev/null)" = "$me" ] || continue
  v=$(tr '\0' '\n' < "$d/environ" 2>/dev/null | grep -m1 '^KAGARI_RUN=') || continue
  s=$(sed 's/^.*) //' "$d/stat" 2>/dev/null)
  t=$(echo "$s" | cut -d' ' -f20)
  case $t in ''|*[!0-9]*) continue ;; esac
  case ${v#KAGARI_RUN=} in ''|*[!A-Za-z0-9._:-]*) continue ;; esac
  u=$(num "$(echo "$s" | cut -d' ' -f12)"); k=$(num "$(echo "$s" | cut -d' ' -f13)")
  r=$(num "$(sed -n 's/^rchar: //p' "$d/io" 2>/dev/null)"); w=$(num "$(sed -n 's/^wchar: //p' "$d/io" 2>/dev/null)")
  echo "${d#/proc/} ${v#KAGARI_RUN=} $((btime + t / tck)) $((u + k)) $((r + w))"
done
exit 0'''


class ObservationError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code if code in ERRORS else "process_scan_failed"


def iso(seconds: float) -> str:
    return datetime.datetime.fromtimestamp(int(seconds), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def timespan(text: str) -> Optional[float]:
    """Seconds of a systemd time span (`1w 2d 28min 45.684329s`); None when it is empty, `0` or malformed."""
    parts = text.split()
    matches = [SPAN_PART.fullmatch(part) for part in parts]
    if not parts or not all(matches):
        return None
    seconds = sum(float(m.group(1)) * SPAN_SECONDS[m.group(2)] for m in matches if m)
    return seconds if seconds > 0 else None


def utc_seconds(text: str) -> Optional[float]:
    """Epoch seconds of a systemd timestamp shown in UTC (`Mon 2026-12-07 10:10:00 UTC`); None otherwise."""
    when = SYSTEMD_TIME.fullmatch(text.strip())
    if not when or when.group(2) != "UTC":
        return None
    try:
        parsed = datetime.datetime.strptime(when.group(1), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return parsed.replace(tzinfo=datetime.timezone.utc).timestamp()


def parse_bind(text: str) -> Optional[Tuple[str, int]]:
    """(host, port) of `IPv4:PORT` or `[IPv6]:PORT`; None when it is anything else."""
    match = re.fullmatch(r"(\[[0-9A-Fa-f:.]+\]|[0-9.]+):([0-9]{1,5})", text)
    if not match:
        return None
    bracketed, host, port = match.group(1).startswith("["), match.group(1).strip("[]"), int(match.group(2))
    try:
        version = ipaddress.ip_address(host).version
    except ValueError:
        return None
    return (host, port) if 1 <= port <= 65535 and bracketed == (version == 6) else None


def valid_bind(value: object) -> Optional[str]:
    """The value when it is a well-formed bind (a receipt's `api_bind`), else None."""
    return value if isinstance(value, str) and parse_bind(value) else None


def check_bind(value: Optional[str]) -> None:
    """`install --api-bind`: None (not given) passes; anything malformed is a ValueError."""
    if value is not None and parse_bind(value) is None:
        raise ValueError("--api-bind must be HOST:PORT (an IPv4 address, or [IPv6]:PORT): %r" % value)


def format_bind(host: str, port: int) -> str:
    return "[%s]:%d" % (host, port) if ":" in host else "%s:%d" % (host, port)


def read_bind(path: str, log: Callable[[str], None], default: Tuple[str, int] = (DEFAULT_HOST, DEFAULT_PORT)) -> Tuple[str, int]:
    """The bind address in the file; the loopback default (with the reason logged) when it is missing or bad."""
    fallback = format_bind(*default)
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.readline().strip()
    except (OSError, UnicodeDecodeError) as error:
        log("api: %s cannot be read (%s); binding the loopback %s" % (path, error.__class__.__name__, fallback))
        return default
    parsed = parse_bind(text)
    if parsed is None:
        log("api: %s must hold one line HOST:PORT (IPv4, or [IPv6]); binding the loopback %s" % (path, fallback))
        return default
    return parsed


def read_targets(path: str) -> List[str]:
    """OWNER/REPO of every well-formed row of the targets file (missing file: none)."""
    try:
        with open(path, encoding="utf-8") as handle:
            rows = [line.split() for line in handle]
    except (OSError, UnicodeDecodeError):
        return []
    found = [row[0] for row in rows if row and not row[0].startswith("#")]
    return [repo for repo in found if NAME.fullmatch(repo.replace("/", "__", 1)) and repo.count("/") == 1]


def pick(value: Any, shape: Any) -> Any:
    """Allow-list projection: `None` = a scalar, a dict = these keys only, a one-item list = a list of that shape."""
    if shape is None:
        return value if value is None or isinstance(value, (bool, int, float, str)) else None
    if isinstance(shape, list):
        return [pick(item, shape[0]) for item in value] if isinstance(value, list) else None
    if not isinstance(value, dict):
        return None
    return {key: pick(value.get(key), sub) for key, sub in shape.items()}


SNAPSHOT_SHAPE = {  # kagari_mvi_orientation.project and error_snapshot, field by field
    "schema": None, "produced_at": None, "observation": {"status": None, "error_code": None}, "repo": None,
    "plan": {"status": None, "sources": [None], "done": None, "total": None},
    "issues": [{"number": None, "state": None, "blocked_kind": None}],
    "prs": {"recent": [{"number": None, "issue": None, "state": None}], "omitted": None},
    "tags": [None], "changes": [{"number": None, "from": None, "to": None}],
    "next": [{"waiting_for": None, "issue": None}],
}


class Observer:
    """Read-only facts; every path and command can be replaced so that the tests touch no real host."""

    def __init__(self, run: Runner = subprocess_runner, workdir: str = WORKDIR, slots_config: str = slots.CONFIG,
                 targets: str = TARGETS, orientation_dir: str = orientation.DEFAULT_DIR,
                 now: Callable[[], float] = time.time, scan_prefix: Sequence[str] = SCAN_PREFIX,
                 log: Callable[[str], None] = lambda message: print(message, file=sys.stderr),
                 clock: Callable[[], float] = time.monotonic, cache_seconds: float = STATUS_CACHE_SECONDS) -> None:
        self.run, self.workdir, self.slots_config, self.targets = run, workdir, slots_config, targets
        self.orientation_dir, self.now, self.scan_prefix, self.log = orientation_dir, now, list(scan_prefix), log
        self.clock, self.cache_seconds, self.lock = clock, cache_seconds, threading.Lock()
        self.last: Optional[Dict[str, Any]] = None  # the latest observation, and when (clock) it was made
        self.last_at, self.generation = 0.0, 0
        self.moved: Dict[str, Tuple[Tuple[Any, ...], float]] = {}  # mark -> ((pids, CPU, I/O), last moved) (#621)

    def unit(self, name: str, prop: str, field: str) -> Dict[str, Any]:
        timer = prop == "NextElapseUSecMonotonic"
        extra = ["-p", TIMER_REALTIME] if timer else []
        try:
            out = self.run(["systemctl", "show", "-p", "ActiveState", "-p", prop] + extra + [name])
        except (CommandError, OSError):
            return {"state": "unknown", field: None}
        values = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        state = values.get("ActiveState", "")
        state = state if UNIT_STATE.fullmatch(state) else "unknown"
        if timer:
            return {"state": state, field: self.next_elapse(values.get(prop, ""), values.get(TIMER_REALTIME, ""))}
        when = SYSTEMD_TIME.fullmatch(values.get(prop, "").strip())
        return {"state": state, field: " ".join(part for part in when.groups() if part) if when else None}

    def next_elapse(self, monotonic: str, realtime: str) -> Optional[str]:
        """The timer's next elapse as UTC `YYYY-MM-DDTHH:MM:SSZ` (#619): the monotonic one is moved to wall time by
        its distance from the monotonic clock now; the earlier of it and a UTC realtime one; None if neither reads."""
        found = [utc_seconds(realtime)]
        span = timespan(monotonic)
        if span is not None:
            found.append(self.now() + (span - self.clock()))
        known = [seconds for seconds in found if seconds is not None]
        return iso(min(known)) if known else None

    def scan(self) -> List[Tuple[str, str, int, str, int, Tuple[Any, ...]]]:
        """(owner, repo name, issue, stage, start, (mark, pids, CPU, I/O)) per run: the earliest start of the run's
        processes, and their CPU time and I/O summed (#621). The mark stays inside the API (never answered)."""
        try:
            out = self.run(self.scan_prefix + ["sh", "-c", SCAN_SCRIPT], timeout=SCAN_TIMEOUT_SECONDS)
        except (CommandError, OSError):
            raise ObservationError("process_scan_failed")
        runs: Dict[str, List[Any]] = {}  # mark -> [key, earliest start, pids, CPU, I/O]
        for line in out.splitlines():
            fields = SCAN_LINE.fullmatch(line.strip())
            if not fields:
                raise ObservationError("invalid_scan_output")
            mark = MARK.fullmatch(fields.group(2))
            if not mark:  # not a mark the runner makes: not a run
                continue
            pid, start, cpu, io = (int(fields.group(i)) for i in (1, 3, 4, 5))
            key = (mark.group(1), mark.group(2), int(mark.group(3)), mark.group(4))
            seen = runs.setdefault(fields.group(2), [key, start, set(), 0, 0])
            seen[1], seen[3], seen[4] = min(seen[1], start), seen[3] + cpu, seen[4] + io
            seen[2].add(pid)
        found = [key + (start, (mark, frozenset(pids), cpu, io))
                 for mark, (key, start, pids, cpu, io) in runs.items()]
        return sorted(found, key=lambda run: run[:5])

    def runs(self) -> List[Dict[str, Any]]:
        """`last_activity_at` is when the run last moved (#621): the observation at which its processes' summed CPU
        time or I/O, or the set of its processes, changed; the first observation of a run counts as a move (not
        its start, so a restart of the API never reads a long run as stuck). Kept in memory only (ADR-0007 D2);
        the tracking of a run whose mark is gone is dropped."""
        now, found, moved = self.now(), [], {}
        for owner, name, number, stage, start, (mark, pids, cpu, io) in self.scan():
            seen = (pids, cpu, io)
            before = self.moved.get(mark)
            last = before[1] if before is not None and before[0] == seen else now
            moved[mark] = (seen, last)
            found.append({"repo": "%s/%s" % (owner, name), "issue": number, "stage": stage,
                          "started_at": iso(start), "last_activity_at": iso(last),
                          "suspected_stuck": now - last > STUCK_SECONDS[stage]})
        self.moved = moved
        return found

    def slots_used(self, count: int) -> int:
        """Slots held now: each lock is tried without blocking and let go at once; nothing is created."""
        used = 0
        for index in range(1, count + 1):
            try:
                descriptor = os.open(os.path.join(slots.slots_dir(self.workdir), "slot-%d" % index),
                                     os.O_RDONLY | os.O_NOFOLLOW)
            except FileNotFoundError:
                continue  # never taken since the directory was made: free
            except OSError:
                raise ObservationError("slots_unreadable")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError as error:
                if error.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                    raise ObservationError("slots_unreadable")
                used += 1
            finally:
                os.close(descriptor)
        return used

    def status(self) -> Dict[str, Any]:
        """The shared observation (#618): reused for `cache_seconds` when it succeeded; a failure is retried by the
        next request. A request that arrives while an observation runs waits for it and takes its result (one sudo).
        `produced_at` is always now."""
        arrived = self.generation
        with self.lock:
            fresh = (self.last is not None and self.last["observation"]["status"] == "ok"
                     and self.clock() - self.last_at < self.cache_seconds)
            if self.generation == arrived and not fresh:  # nothing finished since this request came: observe
                self.last, self.last_at = self.observe(), self.clock()
                self.generation += 1
            doc = dict(self.last)
        doc["produced_at"] = iso(self.now())
        return doc

    def observe(self) -> Dict[str, Any]:
        count = slots.read_slots(self.slots_config, self.log)
        doc = {"schema": STATUS_SCHEMA, "produced_at": iso(self.now()),
               "service": self.unit(*UNITS["service"]), "timer": self.unit(*UNITS["timer"]),
               "slots": {"n": count, "used": None}, "runs": None, "observation": {"status": "ok", "error_code": None}}
        try:
            runs, used = self.runs(), self.slots_used(count)
        except ObservationError as error:  # runs stays null: never an empty list that reads "nothing runs"
            self.log("api: observation failed: %s" % error.code)
            doc["observation"] = {"status": "error", "error_code": error.code}
            return doc
        doc["runs"], doc["slots"]["used"] = runs, used
        return doc

    def snapshot_path(self, name: str) -> str:
        return os.path.join(self.orientation_dir, "orientation-%s.json" % name)

    def read_snapshot(self, name: str) -> Optional[Dict[str, Any]]:
        try:
            with open(self.snapshot_path(name), "rb") as handle:
                data = handle.read(orientation.MAX_BYTES + 1)
            if len(data) > orientation.MAX_BYTES:
                return None
            loaded = json.loads(data.decode("utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(loaded, dict) or loaded.get("schema") != orientation.SCHEMA:
            return None
        return pick(loaded, SNAPSHOT_SHAPE)

    def registered(self) -> Dict[str, str]:
        return {repo.replace("/", "__", 1): repo for repo in read_targets(self.targets)}

    def orientation_index(self) -> Dict[str, Any]:
        listed = []
        for name, repo in sorted(self.registered().items()):
            snapshot = self.read_snapshot(name) or {}
            stamp = snapshot.get("produced_at")
            listed.append({"repo": repo, "name": name,
                           "produced_at": stamp if isinstance(stamp, str) and STAMP.fullmatch(stamp) else None})
        return {"schema": INDEX_SCHEMA, "produced_at": iso(self.now()), "targets": listed}

    def snapshot(self, name: str) -> Optional[Dict[str, Any]]:
        """The snapshot of a registered target; None (404) for any other or a malformed name."""
        if not NAME.fullmatch(name) or ".." in name or name not in self.registered():
            return None
        return self.read_snapshot(name)


def route(observer: Observer, path: str) -> Tuple[int, Dict[str, Any]]:
    """Fixed paths only. The path is not percent-decoded, so `%2F` and the like never match a name."""
    if path == "/healthz":
        return 200, {"status": "ok"}
    if path == "/v1/status":
        return 200, observer.status()
    if path == "/v1/orientation":
        return 200, observer.orientation_index()
    if path.startswith("/v1/orientation/"):
        found = observer.snapshot(path[len("/v1/orientation/"):])
        if found is not None:
            return 200, found
    return 404, {"error": "not_found"}


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "kagari-mvi-api", ""
    timeout = CONNECTION_TIMEOUT_SECONDS  # the socket's read timeout: an idle connection is closed, not kept

    def do_GET(self) -> None:  # noqa: N802 - the name the server looks up
        self.answer(*route(self.server.observer, urllib.parse.urlsplit(self.path).path), body=True)

    def do_HEAD(self) -> None:  # noqa: N802
        self.answer(*route(self.server.observer, urllib.parse.urlsplit(self.path).path), body=False)

    def refuse(self) -> None:
        self.answer(405, {"error": "method_not_allowed"}, body=True)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("do_"):  # POST, PUT, DELETE, PATCH, any other method: 405, not 501
            return self.refuse
        raise AttributeError(name)

    def answer(self, code: int, doc: Dict[str, Any], body: bool) -> None:
        data = (json.dumps(doc, sort_keys=True) + "\n").encode("utf-8")
        if len(data) > MAX_RESPONSE_BYTES:
            code, data = 500, b'{"error": "too_large"}\n'
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if code == 405:
            self.send_header("Allow", "GET, HEAD")
        self.end_headers()
        if body:
            self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class's name
        self.server.log("api: %s %s" % (self.address_string(), format % args))


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: Tuple[str, int], observer: Observer, log: Callable[[str], None]) -> None:
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        self.observer, self.log = observer, log
        super().__init__(address, Handler)


def build_server(config: str = CONFIG, observer: Optional[Observer] = None,
                 log: Callable[[str], None] = lambda message: print(message, file=sys.stderr),
                 default: Tuple[str, int] = (DEFAULT_HOST, DEFAULT_PORT)) -> Server:
    address = read_bind(config, log, default)
    server = Server(address, observer or Observer(log=log), log)
    log("api: serving on %s (read-only: GET and HEAD)" % format_bind(address[0], server.server_address[1]))
    return server


def serve() -> int:
    server = build_server()
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


def unit_text(cmd: str, user: str) -> str:
    """The generated `kagari-mvi-api.service` (ADR-0014 D1): always on, its own unit, beside the timer."""
    return ("[Unit]\nDescription=KAGARI MVI: read-only API (ADR-0014)\nAfter=network-online.target\n"
            "Wants=network-online.target\n\n[Service]\nType=simple\nUser=%s\nExecStart=%s api-serve\n"
            "Restart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=multi-user.target\n" % (user, cmd))


def status_line(read: Callable[[str], str], run: Runner, log: Callable[[str], None]) -> str:
    """`status`: the bind in the file (loopback when it is missing or bad, as the service reads it) and the state."""
    host, port = read_bind(read(CONFIG), log)
    try:
        state = run(["systemctl", "show", "-p", "ActiveState", "--value", "kagari-mvi-api.service"]).strip()
    except CommandError:
        state = "unknown"
    return "api        bind %s (kagari-mvi-api.service %s)" % (format_bind(host, port), state or "unknown")
