"""Tests for the per-run mark (KAGARI_RUN) that scopes `kill_agent_processes` (#584)."""
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_exec as ex  # noqa: E402
from kagari_mvi_testkit import FakeRunner  # noqa: E402
from test_kagari_mvi_run import RunOnceTest  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def mark_of(argv):
    entry = next(a for a in argv if a.startswith("KAGARI_RUN="))
    return entry[len("KAGARI_RUN="):]


class LocalKiller(ex.AgentSteps):
    """Runs the real kill script as the current user, in place of `sudo -u <agent>`."""
    agent_user, slug = "me", "o__r"

    def run(self, args, **kwargs):
        assert list(args[:6]) == ["sudo", "-n", "-u", "me", "-H", "--"]
        subprocess.run(list(args[6:]), check=True, timeout=30)


def alive(pid):
    try:
        with open("/proc/%d/stat" % pid) as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


class Procs:
    """Real `sleep` processes with a KAGARI_RUN value (None: no value); `detached` ones leave via setsid."""

    def __init__(self, test):
        self.pids, self.popens = [], []
        test.addCleanup(self.stop)

    def start(self, value, detached=False):
        env = {k: v for k, v in os.environ.items() if k != "KAGARI_RUN"}
        if value is not None:
            env["KAGARI_RUN"] = value
        if detached:
            out = subprocess.run(["sh", "-c", "setsid sleep 60 >/dev/null 2>&1 & echo $!"], env=env,
                                 capture_output=True, text=True, check=True).stdout
            pid = int(out)
        else:
            proc = subprocess.Popen(["sleep", "60"], env=env)
            self.popens.append(proc)
            pid = proc.pid
        self.pids.append(pid)
        return pid

    def stop(self):
        for pid in self.pids:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        for proc in self.popens:
            proc.wait()

    def dead(self, pid):
        for proc in self.popens:
            if proc.pid == pid:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        for _ in range(50):
            if not alive(pid):
                return True
            time.sleep(0.1)
        return False


class MarkInEnvironmentTest(unittest.TestCase):
    routes, run_worker = RunOnceTest.routes, RunOnceTest.run_worker

    def test_every_agent_path_gets_a_fresh_mark_in_its_environment(self):
        marks = []
        for _ in range(2):
            runner = FakeRunner(self.routes())
            self.assertEqual(self.run_worker(runner), 0)
            sudo = [a for a, _, _ in runner.calls if a[0] == "sudo" and any(x.startswith("KAGARI_RUN=") for x in a)]
            self.assertEqual(len(sudo), 2)  # Claude and the runner's own test run
            marks.append([mark_of(a) for a in sudo])
        for agent, test in marks:
            self.assertRegex(agent, r"^o__r:7:agent:[0-9a-f]{16}$")
            self.assertRegex(test, r"^o__r:7:test:[0-9a-f]{16}$")
        self.assertNotEqual(marks[0][0], marks[1][0])
        self.assertNotEqual(marks[0][1], marks[1][1])

    def test_the_review_launch_carries_a_mark_too(self):
        calls = []
        worker = mvi.Worker("o/r", run=lambda args, cwd=None, input=None, timeout=None: (
            calls.append(list(args)) or '{"type":"result","result":"x"}'), log=lambda _: None)
        with tempfile.TemporaryDirectory() as tmp:
            for _ in range(2):
                worker.run_review(tmp, tmp, 9, ["c"], "diff", "report")
        marks = [mark_of(a) for a in calls]
        self.assertEqual(len(set(marks)), 2)
        self.assertTrue(all(re.match(r"^o__r:9:review:[0-9a-f]{16}$", m) for m in marks))

    def test_review_and_cleanup_still_stop_their_issue_before_touching_the_directories(self):
        worker = mvi.Worker("o/r", run=FakeRunner({}), log=lambda _: None)
        seen = []
        worker.kill_agent_processes = lambda **kw: seen.append(kw)
        with tempfile.TemporaryDirectory() as tmp:
            worker.prepare_review_dir(tmp, 7, "abc")
            worker.remove_merged(tmp, tmp, 8, "kagari/issue-8")
        self.assertEqual(seen, [{"prefix": "o__r:7:"}, {"prefix": "o__r:8:"}])

    def test_a_scope_is_always_required(self):
        worker = LocalKiller()
        for args in ({}, {"mark": "a", "prefix": "b"}, {"mark": ""}, {"prefix": ""}):
            with self.assertRaises(ValueError):
                worker.kill_agent_processes(**args)

    def test_no_call_without_a_scope_is_left_in_the_code(self):
        for name in sorted(os.listdir(HERE)):
            if name.endswith(".py") and not name.startswith("test_"):
                with open(os.path.join(HERE, name), encoding="utf-8") as handle:
                    text = handle.read()
                self.assertNotRegex(text, r"kill_agent_processes\(\s*\)", name)
                self.assertNotIn("kill -KILL -1", text, name)


class KillScopeTest(unittest.TestCase):
    def setUp(self):
        self.procs, self.worker = Procs(self), LocalKiller()

    def test_only_the_matching_mark_dies_including_a_setsid_child(self):
        mine = self.procs.start("o__r:7:agent:aaaa")
        escaped = self.procs.start("o__r:7:agent:aaaa", detached=True)
        other = self.procs.start("o__r:7:agent:bbbb")
        longer = self.procs.start("o__r:7:agent:aaaaX")
        bare = self.procs.start(None)
        self.worker.kill_agent_processes(mark="o__r:7:agent:aaaa")
        self.assertTrue(self.procs.dead(mine))
        self.assertTrue(self.procs.dead(escaped))
        for pid in (other, longer, bare):
            self.assertTrue(alive(pid))

    def test_a_prefix_stops_the_same_issue_only(self):
        same = [self.procs.start("o__r:7:agent:aaaa"), self.procs.start("o__r:7:test:bbbb"),
                self.procs.start("o__r:7:review:cccc", detached=True)]
        kept = [self.procs.start("o__r:70:agent:dddd"), self.procs.start("o__r:8:agent:eeee"),
                self.procs.start("x__r:7:agent:ffff"), self.procs.start(None)]
        self.worker.kill_agent_processes(prefix="o__r:7:")
        self.assertTrue(all(self.procs.dead(pid) for pid in same))
        self.assertTrue(all(alive(pid) for pid in kept))

    def test_shell_characters_in_a_mark_neither_break_the_script_nor_widen_it(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: os.path.isdir(tmp) and os.rmdir(tmp))
        for slug in ("o__r; touch %s/x" % tmp, "$(touch %s/y)" % tmp, "a'b\"c d", "`id`", "*", "o__r:7:*"):
            bystander = self.procs.start("o__r:7:agent:zzzz")
            target = self.procs.start(slug + ":7:agent:aaaa")
            self.worker.kill_agent_processes(mark=slug + ":7:agent:aaaa")
            self.assertTrue(self.procs.dead(target), slug)
            self.assertTrue(alive(bystander), slug)
            self.worker.kill_agent_processes(prefix=slug + ":")
            self.assertTrue(alive(bystander), slug)
        self.assertEqual(os.listdir(tmp), [])  # nothing was expanded by a shell
        self.assertTrue(alive(bystander))


if __name__ == "__main__":
    unittest.main()
