"""#611: the read-only API (`api-serve`) and the `kagari-mvi-api.service` that `install` generates (ADR-0014 stage 1)."""
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_api as api  # noqa: E402
import kagari_mvi_host as host  # noqa: E402
import kagari_mvi_orientation as orientation  # noqa: E402
from kagari_mvi_exec import CommandError, subprocess_runner  # noqa: E402
from test_kagari_mvi_host import FakeSystem, HostBase  # noqa: E402

TOKEN = "deadbeefcafe0611"  # the random part of a mark: a run identifier, never answered
UNIT_OUT = {"kagari-mvi.service": "ActiveState=active\nStateChangeTimestamp=Mon 2026-12-07 10:00:00 UTC\n",
            "kagari-mvi.timer": "ActiveState=active\nNextElapseUSecRealtime=Mon 2026-12-07 10:10:00 UTC\n"
                                "NextElapseUSecMonotonic=0\n"}


class FakeRun:
    """systemctl from a table; the scan (`sh -c SCAN_SCRIPT`) runs for real, or returns `scan`, or fails."""

    def __init__(self, scan=None, fail=False):
        self.scan, self.fail, self.calls = scan, fail, []

    def __call__(self, args, cwd=None, input=None, timeout=None):
        args = list(args)
        self.calls.append(args)
        if args[0] == "systemctl":
            return UNIT_OUT.get(args[-1], "")
        if self.fail:
            raise CommandError(args, 1, "sudo: a password is required")
        return subprocess_runner(args, timeout=timeout) if self.scan is None else self.scan


class TableRun(FakeRun):
    """FakeRun whose systemctl answers come from the given table (#619)."""

    def __init__(self, table):
        super().__init__(scan="")
        self.table = table

    def __call__(self, args, cwd=None, input=None, timeout=None):
        if args[0] == "systemctl":
            self.calls.append(list(args))
            return self.table.get(args[-1], "")
        return super().__call__(args, cwd=cwd, input=input, timeout=timeout)


class ApiBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.workdir = os.path.join(self.tmp, "srv")
        self.odir = os.path.join(self.tmp, "orientation")
        self.targets = os.path.join(self.tmp, "targets")
        self.slots_conf = os.path.join(self.tmp, "slots")
        os.makedirs(os.path.join(self.workdir, "wt", "own-a__repo_611"))
        os.makedirs(self.odir)
        self.write(self.targets, "own-a/repo_611 alice\np/q bob 2\n# x/y\n")
        self.write(self.slots_conf, "2\n")
        self.logs, self.now, self.mono = [], time.time(), 1000.0
        self.run = FakeRun()
        self.observer = self.make_observer()

    def make_observer(self, run=None):
        return api.Observer(run=run or self.run, workdir=self.workdir, slots_config=self.slots_conf,
                            targets=self.targets, orientation_dir=self.odir, now=lambda: self.now,
                            scan_prefix=[], log=self.logs.append, clock=lambda: self.mono)

    def expire(self):  # past the shared observation's lifetime (#618)
        self.mono += api.STATUS_CACHE_SECONDS

    def write(self, path, text):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def snapshot(self, name, **extra):
        doc = orientation.error_snapshot(name.replace("__", "/"), "github_api_failed", "2026-12-07T01:00:00Z")
        doc.update(extra)
        self.write(os.path.join(self.odir, "orientation-%s.json" % name), json.dumps(doc))
        return doc

    def audit(self, number, age):
        path = os.path.join(self.workdir, "wt", "own-a__repo_611", "issue-%d.audit.jsonl" % number)
        self.write(path, '{"tool": "Bash"}\n')
        os.utime(path, (self.now - age, self.now - age))
        return path

    def sleeper(self, mark):
        proc = subprocess.Popen(["sleep", "60"], env=dict(os.environ, KAGARI_RUN=mark))
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        return proc

    def mine(self, doc):  # other runs (this very test run has a KAGARI_RUN) are not ours to check
        return [run for run in doc["runs"] if run["repo"] == "own-a/repo_611"]

    def serve(self, observer=None):
        server = api.Server(("127.0.0.1", 0), observer or self.observer, self.logs.append)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(5)))
        return server

    def request(self, server, method, path):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
        try:
            conn.request(method, path)
            reply = conn.getresponse()
            return reply.status, {k.lower(): v for k, v in reply.getheaders()}, reply.read()
        finally:
            conn.close()

    def get(self, server, path):
        status, headers, body = self.request(server, "GET", path)
        self.assertEqual(headers["content-type"], "application/json")
        return status, json.loads(body)


class MethodTest(ApiBase):
    def test_only_get_and_head_are_served_and_every_other_method_is_405(self):  # AC1
        server = self.serve()
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "CONNECT", "TRACE", "BREW"):
            for path in ("/healthz", "/v1/status", "/v1/orientation", "/nowhere"):
                status, headers, body = self.request(server, method, path)
                with self.subTest(method=method, path=path):
                    self.assertEqual(status, 405)
                    self.assertEqual(headers["allow"], "GET, HEAD")
                    self.assertEqual(json.loads(body), {"error": "method_not_allowed"})
        self.assertEqual(self.get(server, "/healthz"), (200, {"status": "ok"}))
        status, headers, body = self.request(server, "HEAD", "/healthz")
        self.assertEqual((status, body, headers["content-type"]), (200, b"", "application/json"))
        self.assertEqual(self.get(server, "/etc/passwd")[0], 404)  # fixed paths only

    def test_a_response_over_the_size_limit_is_refused(self):  # AC6 (要件 6)
        server = self.serve()
        with mock.patch.object(api, "MAX_RESPONSE_BYTES", 10):
            self.assertEqual(self.get(server, "/v1/status"), (500, {"error": "too_large"}))
        self.assertEqual(self.get(server, "/v1/status")[0], 200)


def line(pid, issue, stage, start, cpu=0, io=0, token=TOKEN):
    return "%d own-a__repo_611:%d:%s:%s %d %d %d\n" % (pid, issue, stage, token, start, cpu, io)


WORKER = """import os, sys, time
with open(sys.argv[1], "rb") as handle:
    handle.read()
end = time.process_time() + 0.3
while time.process_time() < end:
    pass
print("ready", flush=True)
time.sleep(60)
"""


class RunTest(ApiBase):
    def test_a_real_process_with_a_mark_gives_repo_issue_stage_and_start(self):  # AC2
        before = int(time.time())
        proc = self.sleeper("own-a__repo_611:7:test:" + TOKEN)
        time.sleep(0.3)
        doc = self.observer.status()
        self.assertEqual(doc["observation"], {"status": "ok", "error_code": None})
        runs = self.mine(doc)
        self.assertEqual([(r["repo"], r["issue"], r["stage"]) for r in runs], [("own-a/repo_611", 7, "test")])
        started = api.iso(before)
        self.assertLessEqual(abs(int(time.mktime(time.strptime(runs[0]["started_at"], "%Y-%m-%dT%H:%M:%SZ")))
                                 - int(time.mktime(time.strptime(started, "%Y-%m-%dT%H:%M:%SZ")))), 3)
        self.assertEqual(runs[0]["last_activity_at"], api.iso(self.now))  # first seen: the observation time
        self.assertFalse(runs[0]["suspected_stuck"])
        self.assertEqual(self.run.calls[-1], ["sh", "-c", api.SCAN_SCRIPT])  # no mark passed as an argument
        proc.kill()

    def test_the_scan_reports_cpu_time_and_io_of_a_real_process(self):  # #621 AC1
        mark = "own-a__repo_611:8:agent:" + TOKEN
        proc = subprocess.Popen([sys.executable, "-c", WORKER, __file__], stdout=subprocess.PIPE,
                                env=dict(os.environ, KAGARI_RUN=mark))
        self.addCleanup(lambda: (proc.kill(), proc.wait(), proc.stdout.close()))
        self.assertEqual(proc.stdout.readline(), b"ready\n")
        out = subprocess_runner(["sh", "-c", api.SCAN_SCRIPT])
        rows = [row.split() for row in out.splitlines() if row.split()[0] == str(proc.pid)]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], mark)
        self.assertGreater(int(rows[0][3]), 0)  # utime+stime: 0.3 s of CPU is many jiffies
        self.assertGreater(int(rows[0][4]), os.path.getsize(__file__))  # rchar+wchar: it read this file
        self.assertRegex(out, r"\A(?:%s\n)*\Z" % api.SCAN_LINE.pattern)

    def test_an_unreadable_cpu_or_io_value_is_0_and_the_line_stays(self):  # #621 AC1
        fake = os.path.join(self.tmp, "proc")
        os.makedirs(os.path.join(fake, "41"))
        os.makedirs(os.path.join(fake, "42"))
        self.write(os.path.join(fake, "stat"), "cpu 1 2 3\nbtime 1000\n")
        rest = " ".join(["S"] + ["1"] * 10 + ["7", "5"] + ["0"] * 6 + ["500", "0"])  # utime 7, stime 5, start 500
        for pid in ("41", "42"):
            self.write(os.path.join(fake, pid, "environ"), "A=1\0KAGARI_RUN=own-a__repo_611:%s:agent:ab\0" % pid)
        self.write(os.path.join(fake, "41", "stat"), "41 (a b) " + rest + "\n")  # no io file: I/O is 0
        self.write(os.path.join(fake, "42", "stat"), "42 (c) " + rest.replace(" 7 5 ", " x  ") + "\n")
        self.write(os.path.join(fake, "42", "io"), "rchar: 300\nwchar: 45\nsyscr: 9\n")
        out = subprocess_runner(["sh", "-c", api.SCAN_SCRIPT.replace("/proc", fake)])
        tck = int(subprocess_runner(["getconf", "CLK_TCK"]))
        self.assertEqual(sorted(out.splitlines()),
                         ["41 own-a__repo_611:41:agent:ab %d 12 0" % (1000 + 500 // tck),
                          "42 own-a__repo_611:42:agent:ab %d 0 345" % (1000 + 500 // tck)])

    def test_no_process_no_run(self):  # AC3
        proc = self.sleeper("own-a__repo_611:9:agent:" + TOKEN)
        time.sleep(0.3)
        self.assertEqual(len(self.mine(self.observer.status())), 1)
        proc.kill()
        proc.wait()
        self.expire()
        doc = self.observer.status()
        self.assertEqual(doc["observation"], {"status": "ok", "error_code": None})
        self.assertEqual(self.mine(doc), [])


class ActivityTest(ApiBase):  # #621: last_activity_at from changes of CPU time, I/O and the process set
    def setUp(self):
        super().setUp()
        self.start = int(self.now) - 3 * 3600  # a long run: started three hours ago
        self.run = FakeRun(scan="")
        self.observer = self.make_observer(self.run)

    def look(self, scan, later=0):
        self.now += later
        self.expire()
        self.run.scan = scan
        doc = self.observer.status()
        self.assertEqual(doc["observation"]["status"], "ok")
        return doc["runs"]

    def test_first_seen_is_the_observation_time_not_the_start(self):  # AC4
        runs = self.look(line(10, 1, "agent", self.start, 50, 900) + line(11, 2, "test", self.start) +
                         line(12, 3, "review", self.start))
        self.assertEqual([(r["started_at"], r["last_activity_at"], r["suspected_stuck"]) for r in runs],
                         [(api.iso(self.start), api.iso(self.now), False)] * 3)

    def test_a_change_of_cpu_or_io_moves_last_activity_to_that_observation(self):  # AC2
        first = self.now
        self.look(line(10, 1, "agent", self.start, 50, 900) + line(11, 1, "agent", self.start, 5, 10))
        for cpu, io in ((51, 900), (51, 901)):  # CPU grew, then I/O grew (summed over the run's processes)
            run = self.look(line(10, 1, "agent", self.start, cpu, io) + line(11, 1, "agent", self.start, 5, 10),
                            later=600)[0]
            self.assertEqual(run["last_activity_at"], api.iso(self.now))
            self.assertGreater(self.now, first)
            self.assertFalse(run["suspected_stuck"])

    def test_without_change_last_activity_stays_and_turns_stuck_past_the_threshold(self):  # AC3
        for stage, limit in (("agent", api.STUCK_AGENT_SECONDS), ("test", api.STUCK_TEST_SECONDS),
                             ("review", api.STUCK_REVIEW_SECONDS)):
            with self.subTest(stage=stage):
                self.observer = self.make_observer(self.run)
                seen = self.now
                scan = line(10, 1, stage, self.start, 50, 900)
                self.look(scan)
                run = self.look(scan, later=limit)[0]  # exactly the threshold: not yet
                self.assertEqual((run["last_activity_at"], run["suspected_stuck"]), (api.iso(seen), False))
                run = self.look(scan, later=1)[0]
                self.assertEqual((run["last_activity_at"], run["suspected_stuck"]), (api.iso(seen), True))
                run = self.look(line(10, 1, stage, self.start, 50, 901), later=1)[0]  # it moved again
                self.assertEqual((run["last_activity_at"], run["suspected_stuck"]), (api.iso(self.now), False))
        self.assertEqual(api.STUCK_TEST_SECONDS, api.TEST_TIMEOUT)

    def test_a_change_of_the_process_set_counts_as_a_move(self):  # AC5
        a, b = line(10, 1, "agent", self.start, 50, 900), line(11, 1, "agent", self.start, 0, 0)
        self.look(a + b)
        for scan in (a, a + b, b.replace("11 ", "12 ", 1) + a):  # ended; started; another with the same sums
            run = self.look(scan, later=api.STUCK_AGENT_SECONDS + 60)[0]
            self.assertEqual((run["last_activity_at"], run["suspected_stuck"]), (api.iso(self.now), False))
        run = self.look(a + line(12, 1, "agent", self.start, 0, 0), later=api.STUCK_AGENT_SECONDS + 60)[0]
        self.assertTrue(run["suspected_stuck"])  # the same set and sums: no move

    def test_the_tracking_of_an_ended_run_is_dropped(self):  # AC6
        keep, gone = line(10, 1, "agent", self.start, 5, 5), line(20, 2, "agent", self.start, 5, 5, token="beef")
        first = self.now
        self.look(keep + gone)
        self.assertEqual(len(self.observer.moved), 2)
        self.look(keep, later=60)
        self.assertEqual(list(self.observer.moved), ["own-a__repo_611:1:agent:" + TOKEN])
        run = self.look(keep + gone, later=api.STUCK_AGENT_SECONDS + 60)  # the same mark again: seen anew
        self.assertEqual([(r["issue"], r["last_activity_at"], r["suspected_stuck"]) for r in run],
                         [(1, api.iso(first), True), (2, api.iso(self.now), False)])
        self.look("", later=1)
        self.assertEqual(self.observer.moved, {})

    def test_a_failed_scan_keeps_the_tracking(self):  # AC6: an error is not "the run ended"
        scan = line(10, 1, "agent", self.start, 5, 5)
        self.look(scan)
        self.run.fail = True
        self.expire()
        self.assertEqual(self.observer.status()["observation"]["status"], "error")
        self.run.fail = False
        run = self.look(scan, later=api.STUCK_AGENT_SECONDS + 60)[0]
        self.assertTrue(run["suspected_stuck"])

    def test_the_audit_file_has_no_effect(self):  # AC7
        scan = line(10, 8, "agent", self.start, 5, 5)
        results = []
        for audit in (None, 1, api.STUCK_AGENT_SECONDS + 600):  # no file, just written, written long ago
            self.observer = self.make_observer(self.run)
            if audit is not None:
                self.audit(8, audit)
            first = self.look(scan)
            then = self.look(scan, later=api.STUCK_AGENT_SECONDS + 1)
            results.append([(r["last_activity_at"], r["suspected_stuck"]) for r in first + then])
            self.now -= api.STUCK_AGENT_SECONDS + 1
        self.assertEqual(results, [results[0]] * 3)
        self.assertEqual(results[0], [(api.iso(self.now), False), (api.iso(self.now), True)])


class ObservationErrorTest(ApiBase):
    def test_a_failed_scan_is_an_error_and_never_reads_as_nothing_running(self):  # AC4
        server = self.serve(self.make_observer(FakeRun(fail=True)))
        status, doc = self.get(server, "/v1/status")
        self.assertEqual(status, 200)
        self.assertEqual(doc["observation"], {"status": "error", "error_code": "process_scan_failed"})
        self.assertIsNone(doc["runs"])  # not []: "unknown", not "nothing runs"
        self.assertIsNone(doc["slots"]["used"])
        self.assertIn("api: observation failed: process_scan_failed", self.logs)
        ok = self.make_observer(FakeRun(scan="")).status()  # a good scan with no process: [] and ok
        self.assertEqual((ok["runs"], ok["observation"]["status"]), ([], "ok"))

    def test_malformed_scan_output_is_an_error(self):  # AC4
        doc = self.make_observer(FakeRun(scan="12 own-a__repo_611:1:agent:ab 5 0 0\ngarbage line here x 1\n")).status()
        self.assertEqual(doc["observation"], {"status": "error", "error_code": "invalid_scan_output"})
        self.assertIsNone(doc["runs"])

    def test_slots_held_are_counted_and_released_at_once(self):  # 要件 3
        import kagari_mvi_slots as slots
        held = slots.acquire(self.workdir, 2, 1, lambda _: None)
        self.addCleanup(os.close, held[0])
        doc = self.make_observer(FakeRun(scan="")).status()
        self.assertEqual(doc["slots"], {"n": 2, "used": 1})
        second = slots.acquire(self.workdir, 2, 2, lambda _: None)  # the API let go of slot 2 at once
        self.assertEqual(second[1], 2)
        os.close(second[0])


class OrientationTest(ApiBase):
    def test_only_a_registered_targets_snapshot_and_bad_names_are_404(self):  # AC5
        want = self.snapshot("own-a__repo_611")
        self.snapshot("x__y")  # a file, but not registered
        server = self.serve()
        self.assertEqual(self.get(server, "/v1/orientation/own-a__repo_611"), (200, want))
        for name in ("x__y", "p__q", "", "../own-a__repo_611", "..%2Fown-a__repo_611", "own-a__repo_611/x",
                     "own-a/repo_611", "own-a__repo_611.json", "%2e%2e", "..", "own-a__.."):
            with self.subTest(name=name):
                self.assertEqual(self.get(server, "/v1/orientation/" + name), (404, {"error": "not_found"}))
        status, index = self.get(server, "/v1/orientation")
        self.assertEqual(status, 200)
        self.assertEqual(index["targets"], [{"name": "own-a__repo_611", "produced_at": "2026-12-07T01:00:00Z",
                                             "repo": "own-a/repo_611"},
                                            {"name": "p__q", "produced_at": None, "repo": "p/q"}])

    def test_a_snapshot_of_another_schema_is_not_served(self):  # AC5
        self.snapshot("own-a__repo_611", schema="kagari.mvi.orientation/v1")
        self.assertEqual(self.get(self.serve(), "/v1/orientation/own-a__repo_611")[0], 404)


class AllowListTest(ApiBase):
    def test_no_field_outside_the_allow_list_is_answered(self):  # AC6
        secret = ["ghp_SECRETTOKEN", "comment text that must not leave", self.tmp, "/srv/kagari", TOKEN]
        self.snapshot("own-a__repo_611", token=secret[0], body=secret[1],
                      issues=[{"number": 1, "state": "blocked", "blocked_kind": None, "comment": secret[1],
                               "path": self.tmp + "/srv/kagari/wt", "env": {"GH_TOKEN": secret[0]}}],
                      observation={"status": "ok", "error_code": None, "session_id": TOKEN})
        self.audit(3, 10)
        scan = line(55, 3, "agent", int(self.now) - 30, 7, 9) + line(56, 3, "agent", int(self.now) - 20, 1, 1)
        server = self.serve(self.make_observer(FakeRun(scan=scan)))
        for path in ("/v1/orientation/own-a__repo_611", "/v1/orientation", "/v1/status", "/healthz"):
            status, headers, body = self.request(server, "GET", path)
            text = body.decode("utf-8")
            for word in secret:
                self.assertNotIn(word, text, path)
        doc = self.get(server, "/v1/orientation/own-a__repo_611")[1]
        self.assertEqual(set(doc), set(api.SNAPSHOT_SHAPE))
        self.assertEqual(doc["issues"], [{"number": 1, "state": "blocked", "blocked_kind": None}])
        status = self.get(server, "/v1/status")[1]
        self.assertEqual(set(status), {"schema", "produced_at", "service", "timer", "slots", "runs", "observation"})
        self.assertEqual(len(status["runs"]), 1)  # two processes, one run
        self.assertEqual(set(status["runs"][0]), {"repo", "issue", "stage", "started_at", "last_activity_at",
                                                  "suspected_stuck"})
        self.assertEqual(status["service"], {"state": "active", "since": "2026-12-07 10:00:00 UTC"})
        self.assertEqual(status["timer"], {"state": "active", "next": "2026-12-07T10:10:00Z"})


class TimerNextTest(ApiBase):  # #619
    def timer(self, out):
        run = TableRun(dict(UNIT_OUT, **{"kagari-mvi.timer": out}))
        return self.make_observer(run).status(), run

    def test_a_monotonic_only_timer_answers_a_wall_time_after_now(self):  # AC1
        # OnUnitInactiveSec: Realtime is empty, Monotonic holds the elapse on the monotonic clock (self.mono = 1000 s)
        doc, run = self.timer("ActiveState=active\nNextElapseUSecRealtime=\n"
                              "NextElapseUSecMonotonic=1h 16min 40.5s\n")
        self.assertRegex(doc["timer"]["next"], "^%s$" % api.STAMP.pattern)
        self.assertEqual(doc["timer"], {"state": "active", "next": api.iso(self.now + 4600.5 - 1000)})
        self.assertGreater(doc["timer"]["next"], api.iso(self.now))  # after now (same format sorts as time)
        self.assertIn(["systemctl", "show", "-p", "ActiveState", "-p", "NextElapseUSecMonotonic",
                       "-p", "NextElapseUSecRealtime", "kagari-mvi.timer"], run.calls)

    def test_systemd_timespans_are_read(self):  # AC1
        self.assertEqual(api.timespan("1w 2d 28min 45.684329s"), 604800 + 2 * 86400 + 28 * 60 + 45.684329)
        self.assertEqual(api.timespan("1h 500ms 3us"), 3600 + 0.5 + 3e-6)

    def test_the_earlier_of_realtime_and_monotonic_is_answered(self):  # AC1
        doc = self.timer("ActiveState=active\nNextElapseUSecRealtime=Mon 2000-01-03 00:00:00 UTC\n"
                         "NextElapseUSecMonotonic=2000s\n")[0]
        self.assertEqual(doc["timer"]["next"], "2000-01-03T00:00:00Z")

    def test_empty_or_malformed_values_give_null_and_touch_nothing_else(self):  # AC2
        base = self.timer(UNIT_OUT["kagari-mvi.timer"])[0]
        for value in ("", "0", "soon", "5 min", "12x", "-3s", "16min; rm", "1e9s"):
            for realtime in ("", "n/a", "Mon 2026-12-07 10:10:00 CET", "Mon 2026-13-45 10:10:00 UTC"):
                out = "ActiveState=active\nNextElapseUSecRealtime=%s\nNextElapseUSecMonotonic=%s\n" % (realtime, value)
                doc = self.timer(out)[0]
                with self.subTest(value=value, realtime=realtime):
                    self.assertEqual(doc["timer"], {"state": "active", "next": None})
                    self.assertEqual({k: v for k, v in doc.items() if k not in ("timer", "produced_at")},
                                     {k: v for k, v in base.items() if k not in ("timer", "produced_at")})
        self.assertEqual(self.timer("garbage without equals")[0]["timer"], {"state": "unknown", "next": None})

    def test_status_fields_and_allow_list_are_unchanged(self):  # AC3
        doc = self.timer("ActiveState=active\nNextElapseUSecMonotonic=1h\n")[0]
        self.assertEqual(set(doc), {"schema", "produced_at", "service", "timer", "slots", "runs", "observation"})
        self.assertEqual(set(doc["timer"]), {"state", "next"})
        self.assertEqual(doc["service"], {"state": "active", "since": "2026-12-07 10:00:00 UTC"})
        self.assertEqual(doc["slots"], {"n": 2, "used": 0})
        self.assertEqual((doc["runs"], doc["observation"]), ([], {"status": "ok", "error_code": None}))
        self.assertEqual(api.UNITS["service"], ("kagari-mvi.service", "StateChangeTimestamp", "since"))


class NoWriteTest(ApiBase):
    def tree(self):
        found = {}
        for top, dirs, files in os.walk(self.tmp):
            for name in dirs + files:
                path = os.path.join(top, name)
                info = os.lstat(path)
                found[path] = (info.st_size, info.st_mtime_ns, info.st_mode)
        return found

    def test_serving_every_path_writes_no_file_and_nothing_to_github(self):  # AC9
        import kagari_mvi_slots as slots
        held = slots.acquire(self.workdir, 1, 1, lambda _: None)  # the slot directory and one file exist
        self.addCleanup(os.close, held[0])
        self.snapshot("own-a__repo_611")
        self.audit(4, 10)
        self.sleeper("own-a__repo_611:4:agent:" + TOKEN)
        time.sleep(0.3)
        before = self.tree()
        server = self.serve()
        for method in ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"):
            for path in ("/healthz", "/v1/status", "/v1/orientation", "/v1/orientation/own-a__repo_611",
                         "/v1/orientation/p__q", "/v1/orientation/../x"):
                self.request(server, method, path)
        self.assertEqual(self.tree(), before)
        for call in self.run.calls:  # only `systemctl show` and the read-only scan; no gh, git, curl
            self.assertTrue(call[:2] == ["systemctl", "show"] or call == ["sh", "-c", api.SCAN_SCRIPT], call)
        script = api.SCAN_SCRIPT.replace("2>/dev/null", "")
        for word in (">", "kill", "rm ", "mkdir", "touch", "tee"):
            self.assertNotIn(word, script)
        self.assertEqual(list(api.SCAN_PREFIX), ["sudo", "-n", "-u", "kagari-agent", "-H", "--"])


def scans(run):
    return [call for call in run.calls if call[0] != "systemctl"]


class SlowRun(FakeRun):
    """The scan blocks until `release` is set, so that requests pile up while it runs."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.started, self.release = threading.Event(), threading.Event()

    def __call__(self, args, cwd=None, input=None, timeout=None):
        if args[0] != "systemctl":
            self.started.set()
            self.release.wait(10)
        return super().__call__(args, cwd, input, timeout)


class CacheTest(ApiBase):  # #618
    def test_requests_within_the_lifetime_share_one_scan_and_systemctl(self):  # AC1
        self.assertEqual((api.STATUS_CACHE_SECONDS, api.CONNECTION_TIMEOUT_SECONDS), (3, 10))
        run = FakeRun(scan="")
        server = self.serve(self.make_observer(run))
        first = self.get(server, "/v1/status")[1]
        for step in range(5):
            self.mono += (api.STATUS_CACHE_SECONDS - 0.01) / 5
            self.now += 1
            status, doc = self.get(server, "/v1/status")
            self.assertEqual(status, 200)
            self.assertEqual(doc["produced_at"], api.iso(self.now))  # always the present time
            self.assertEqual({k: v for k, v in doc.items() if k != "produced_at"},
                             {k: v for k, v in first.items() if k != "produced_at"})
        self.assertEqual(len(scans(run)), 1)
        self.assertEqual(len([c for c in run.calls if c[0] == "systemctl"]), 2)  # service + timer, once

    def test_after_the_lifetime_the_next_call_observes_again(self):  # AC2
        run = FakeRun(scan="")
        observer = self.make_observer(run)
        observer.status()
        self.mono += api.STATUS_CACHE_SECONDS - 0.01
        observer.status()
        self.assertEqual(len(scans(run)), 1)
        run.scan = line(55, 3, "test", int(self.now) - 30)
        self.mono += 0.02
        doc = observer.status()
        self.assertEqual(len(scans(run)), 2)
        self.assertEqual([(r["issue"], r["stage"]) for r in doc["runs"]], [(3, "test")])  # the new facts

    def test_a_failure_is_retried_by_the_next_call_and_not_kept(self):  # AC3
        run = FakeRun(fail=True)
        observer = self.make_observer(run)
        self.assertEqual(observer.status()["observation"]["status"], "error")
        self.assertEqual(observer.status()["observation"]["status"], "error")
        self.assertEqual(len(scans(run)), 2)  # no time passed, yet tried again
        run.fail, run.scan = False, ""
        doc = observer.status()  # still within 3 s of the failure
        self.assertEqual((doc["observation"]["status"], doc["runs"]), ("ok", []))
        self.assertEqual(len(scans(run)), 3)
        observer.status()
        self.assertEqual(len(scans(run)), 3)  # a success is kept

    def concurrent(self, run, count=5):
        observer = self.make_observer(run)
        results, threads = [], [threading.Thread(target=lambda: results.append(observer.status()))
                                for _ in range(count)]
        threads[0].start()
        self.assertTrue(run.started.wait(5))  # the first request's scan is running
        for thread in threads[1:]:
            thread.start()
        time.sleep(0.3)  # the others are waiting for it
        run.release.set()
        for thread in threads:
            thread.join(10)
        self.assertEqual(len(results), count)
        return observer, results

    def test_requests_during_an_observation_share_it(self):  # AC4
        run = SlowRun(scan="")
        results = self.concurrent(run)[1]
        self.assertEqual(len(scans(run)), 1)
        self.assertTrue(all(doc["runs"] == [] and doc["observation"]["status"] == "ok" for doc in results))

    def test_requests_during_a_failing_observation_share_its_failure(self):  # AC3, AC4
        run = SlowRun(fail=True)
        observer, results = self.concurrent(run)
        self.assertEqual(len(scans(run)), 1)  # waiters do not each start a sudo
        self.assertTrue(all(doc["observation"]["error_code"] == "process_scan_failed" for doc in results))
        observer.status()  # a later call retries at once
        self.assertEqual(len(scans(run)), 2)


class ConnectionTimeoutTest(ApiBase):  # #618
    def test_a_silent_connection_is_closed_and_others_are_served(self):  # AC5
        self.assertEqual(api.Handler.timeout, api.CONNECTION_TIMEOUT_SECONDS)
        with mock.patch.object(api.Handler, "timeout", 0.5):
            server = self.serve(self.make_observer(FakeRun(scan="")))
            idle = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=10)
            half = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=10)
            self.addCleanup(idle.close)
            self.addCleanup(half.close)
            half.sendall(b"GET /v1/status HT")  # a request line that never ends
            began = time.monotonic()
            self.assertEqual(self.get(server, "/v1/status")[0], 200)  # not held up by the silent ones
            self.assertEqual(self.get(server, "/healthz"), (200, {"status": "ok"}))
            self.assertEqual(idle.recv(1024), b"")  # closed by the server
            self.assertEqual(half.recv(1024), b"")
            self.assertLess(time.monotonic() - began, 5)


class BindTest(unittest.TestCase):
    def test_missing_or_bad_config_binds_the_loopback_and_logs_why(self):  # AC7
        with tempfile.TemporaryDirectory() as tmp:
            path, logs = os.path.join(tmp, "api"), []
            self.assertEqual(api.read_bind(path, logs.append), ("127.0.0.1", 30003))
            self.assertIn("cannot be read", logs[-1])
            for bad in ("0.0.0.0", "lan-host:80", "1.2.3.4:99999", "1.2.3.4:0", "::1:80", "[1.2.3.4]:80", "", "a b"):
                with open(path, "w") as handle:
                    handle.write(bad + "\n")
                logs.clear()
                with self.subTest(bad=bad):
                    self.assertEqual(api.read_bind(path, logs.append), ("127.0.0.1", 30003))
                    self.assertIn("must hold one line HOST:PORT", logs[0])
                    self.assertIn("loopback 127.0.0.1:30003", logs[0])
            for good, want in (("0.0.0.0:30003", ("0.0.0.0", 30003)), ("[::1]:8080", ("::1", 8080))):
                with open(path, "w") as handle:
                    handle.write(good + "\n")
                self.assertEqual(api.read_bind(path, logs.append), want)

    def test_the_server_binds_the_config_when_good_and_the_loopback_otherwise(self):  # AC7
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        with tempfile.TemporaryDirectory() as tmp:
            path, logs = os.path.join(tmp, "api"), []
            server = api.build_server(path, api.Observer(), logs.append, default=("127.0.0.1", 0))  # no file
            self.assertEqual(server.server_address[0], "127.0.0.1")
            server.server_close()
            self.assertTrue(any("cannot be read" in line and "loopback" in line for line in logs))
            with open(path, "w") as handle:
                handle.write("127.0.0.1:%d\n" % port)
            logs.clear()
            server = api.build_server(path, api.Observer(), logs.append, default=("127.0.0.1", 0))
            self.assertEqual(server.server_address[:2], ("127.0.0.1", port))
            server.server_close()
            self.assertFalse(any("loopback" in line for line in logs))  # a good file: no reason to give


class ChildSystem(FakeSystem):
    """The new checkout's install, which also reads --api-bind (#598 flow)."""

    def child(self, args):
        self.children.append(args)
        rest = args[3:]
        value = rest[rest.index("--api-bind") + 1] if "--api-bind" in rest else None
        child = host.Host(self.root, run=self, out=lambda _: None, api_bind=value)
        return str(child.install())


class InstallTest(HostBase):
    def test_install_api_bind_makes_the_config_the_service_and_the_receipt(self):  # AC8
        self.host = host.Host(self.root, run=self.sys, out=self.lines.append, api_bind="0.0.0.0:30003")
        self.assertEqual(self.host.install(dry_run=True), 0)
        self.assertIn("  enable kagari-mvi-api.service", self.lines)
        self.host.install()
        self.assertEqual(self.read(host.API_CONF), "0.0.0.0:30003\n")
        unit = self.read(host.API_SERVICE)
        for line in ("Type=simple", "User=kagari-runner", "Restart=on-failure", "WantedBy=multi-user.target",
                     "ExecStart=/usr/bin/python3 %s/components/kagari-mvi/kagari_mvi.py api-serve" % host.CHECKOUT):
            self.assertIn(line + "\n", unit)
        self.assertIn(["systemctl", "enable", "--now", "kagari-mvi-api.service"], self.sys.calls)
        data = json.loads(self.read(host.RECEIPT))
        self.assertEqual(data["api_bind"], "0.0.0.0:30003")
        self.assertIn("unit:" + host.API_SERVICE, data["items"])
        self.assertIn("conf:" + host.API_CONF, data["items"])
        self.sys.service_state = "active"
        self.lines.clear()
        self.host.status()
        self.assertIn("api        bind 0.0.0.0:30003 (kagari-mvi-api.service active)", self.lines)
        self.assertTrue(any(line.startswith("ok") and host.API_SERVICE in line for line in self.lines))

    def test_default_is_the_loopback_and_a_bad_bind_is_refused(self):  # AC8
        self.host.install()
        self.assertEqual(self.read(host.API_CONF), "127.0.0.1:30003\n")
        for bad in ("0.0.0.0", "lan:80", "1.2.3.4:70000"):
            with self.assertRaises(ValueError):
                host.Host(self.root, run=self.sys, out=self.lines.append, api_bind=bad)
        self.assertEqual(mvi.parse_args(["install", "--api-bind", "0.0.0.0:1"]).api_bind, "0.0.0.0:1")
        self.assertEqual(mvi.parse_args(["reinstall", "--api-bind", "0.0.0.0:1"]).api_bind, "0.0.0.0:1")

    def test_uninstall_disables_and_removes_the_service_and_the_config(self):  # AC8
        self.host.install()
        self.host.uninstall()
        self.assertIn(["systemctl", "disable", "--now", "kagari-mvi-api.service"], self.sys.calls)
        self.assertFalse(os.path.exists(self.path(host.API_SERVICE)))
        self.assertFalse(os.path.exists(self.path(host.API_CONF)))
        self.assertFalse(any(key.endswith(("kagari-mvi-api.service", "/api")) for key in self.host.load()))

    def test_reinstall_keeps_the_receipts_bind_unless_told(self):  # AC8
        self.sys = ChildSystem(self.root)
        host.Host(self.root, run=self.sys, out=self.lines.append, api_bind="192.168.1.5:30003").install()
        self.assertEqual(host.Host(self.root, run=self.sys, out=self.lines.append).reinstall(), 0)
        self.assertEqual(self.read(host.API_CONF), "192.168.1.5:30003\n")
        self.assertEqual(json.loads(self.read(host.RECEIPT))["api_bind"], "192.168.1.5:30003")
        changed = host.Host(self.root, run=self.sys, out=self.lines.append, api_bind="0.0.0.0:30010")
        self.assertEqual(changed.reinstall(), 0)
        self.assertEqual(self.sys.children[-1][3:], ["--api-bind", "0.0.0.0:30010"])
        self.assertEqual(self.read(host.API_CONF), "0.0.0.0:30010\n")
        self.assertEqual(json.loads(self.read(host.RECEIPT))["api_bind"], "0.0.0.0:30010")

    def test_existing_timer_and_units_are_unchanged(self):  # AC10
        self.host.install()
        self.assertTrue(self.sys.enabled)  # the worker's timer, as before
        self.assertEqual(self.read(host.SERVICE), host.unit_texts()[host.SERVICE])
        self.assertIn(["systemctl", "enable", "--now", "kagari-mvi.timer"], self.sys.calls)
        self.lines.clear()
        self.host.install()
        self.assertEqual(self.lines[-1], "plan: nothing to do")


class ReadmeTest(unittest.TestCase):
    def test_readme_names_what_the_code_does(self):  # README の記述と実装の名前・値
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "README.md"), encoding="utf-8") as handle:
            sec = handle.read().split("## 読み取りの API", 1)[1].split("\n## ", 1)[0]
        for word in ("kagari-mvi-api.service", "Type=simple", "User=kagari-runner", "Restart=on-failure", "api-serve",
                     api.CONFIG, api.DEFAULT_BIND, "--api-bind", "405", "/healthz", "/v1/status", "/v1/orientation",
                     api.STATUS_SCHEMA, "MAX_RESPONSE_BYTES", "suspected_stuck", "STUCK_AGENT_SECONDS", "20 分",
                     "STUCK_REVIEW_SECONDS", "10 分", "TEST_TIMEOUT", ".audit.jsonl", "KAGARI_RUN",
                     "utime", "stime", "rchar", "wchar", "初めて観測", "ファイルには書きません", "追跡は捨てます",
                     "STATUS_CACHE_SECONDS", "3 秒", "CONNECTION_TIMEOUT_SECONDS", "10 秒", "NextElapseUSecMonotonic",
                     "`YYYY-MM-DDTHH:MM:SSZ`", "スロットの確認の限界", "一瞬", "no free slot", "次の周期に再試行",
                     "害はありません") + api.ERRORS:
            self.assertIn(word, sec)
        self.assertEqual((api.STUCK_AGENT_SECONDS, api.STUCK_REVIEW_SECONDS, api.MAX_RESPONSE_BYTES,
                          api.STATUS_CACHE_SECONDS, api.CONNECTION_TIMEOUT_SECONDS), (20 * 60, 10 * 60, 512 * 1024, 3, 10))
        self.assertIn("api        bind HOST:PORT (kagari-mvi-api.service", sec)


if __name__ == "__main__":
    unittest.main()
