"""Tests for the per-repository clone lock in prepare_worktree (#436 stage 3b), with the real flock."""
import fcntl
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_lock as lock  # noqa: E402
from kagari_mvi_testkit import FakeRunner  # noqa: E402
from test_kagari_mvi_run import RunOnceTest  # noqa: E402

QUIET = lambda _: None  # noqa: E731


class SlowRunner(FakeRunner):
    """Records [start, end] of every clone operation and sleeps inside `fetch`."""

    def __init__(self, spans, pause=0.3):
        super().__init__({})
        self.spans, self.pause = spans, pause

    def __call__(self, args, cwd=None, input=None, timeout=None):
        started = time.monotonic()
        if "fetch" in args or "clone" in args:
            time.sleep(self.pause)
        result = super().__call__(args, cwd, input, timeout)
        if "fetch" in args or "clone" in args or "add" in args:
            self.spans.append((cwd or tuple(args), started, time.monotonic()))
        return result


class CloneLockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workdir = self.tmp.name

    def prepare(self, repo, number, runner, log=QUIET):
        return mvi.Worker(repo, run=runner, log=log).prepare_worktree(self.workdir, number, "main")

    def test_two_prepares_on_one_repository_do_not_overlap(self):
        spans = []
        threads = [threading.Thread(target=self.prepare, args=("o/r", n, SlowRunner(spans))) for n in (7, 8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(spans), 4)  # fetch/clone + add each
        # the second run's first operation starts only after the first run's last one has ended
        by_run = sorted(spans, key=lambda s: s[1])
        self.assertGreaterEqual(by_run[2][1], by_run[1][2])
        self.assertGreaterEqual(by_run[2][1] - by_run[0][1], 0.3)

    def test_another_repository_is_not_made_to_wait(self):
        with lock.clone_held(self.workdir, "o__r", 7, QUIET):
            started = time.monotonic()
            self.prepare("o/other", 8, FakeRunner({}))
            self.assertLess(time.monotonic() - started, 1.0)

    def test_a_wait_over_the_limit_blocks_operationally_before_claude(self):
        with lock.clone_held(self.workdir, "o__r", 7, QUIET), mock.patch.object(lock, "CLONE_WAIT", 0.2):
            runner = FakeRunner({})
            with self.assertRaises(mvi.Blocked) as caught:
                self.prepare("o/r", 8, runner)
        self.assertEqual(mvi.classify("worktree", caught.exception)[0], "OPERATIONAL")
        self.assertFalse([a for a, _, _ in runner.calls if "clone" in a or "fetch" in a or a[0] == "sudo"])

    def test_run_once_blocks_with_operational_and_never_starts_claude(self):
        case = RunOnceTest()
        runner = FakeRunner(case.routes())
        with tempfile.TemporaryDirectory() as tmp:
            worker = mvi.Worker("o/r", run=runner, log=QUIET)
            with lock.clone_held(tmp, "o__r", 99, QUIET), mock.patch.object(lock, "CLONE_WAIT", 0.2):
                self.assertEqual(worker.run_once(["upiscium"], tmp), 1)
        self.assertFalse([a for a, _, _ in runner.calls if a[0] == "sudo"])
        self.assertTrue(any("blocked [OPERATIONAL]" in b["body"]
                            for b in runner.api_calls("POST", "repos/o/r/issues/7/comments")))

    def test_the_lock_is_released_when_the_block_raises(self):
        with self.assertRaises(RuntimeError):
            with lock.clone_held(self.workdir, "o__r", 7, QUIET):
                raise RuntimeError("boom")
        with mock.patch.object(lock, "CLONE_WAIT", 0.2), lock.clone_held(self.workdir, "o__r", 8, QUIET):
            pass

    def test_prepare_releases_the_lock_when_git_fails(self):
        runner = FakeRunner({}, fail={"fetch": "boom"})
        os.makedirs(os.path.join(self.workdir, "repos", "o__r", ".git"))
        with self.assertRaises(mvi.CommandError):
            self.prepare("o/r", 7, runner)
        with mock.patch.object(lock, "CLONE_WAIT", 0.2), lock.clone_held(self.workdir, "o__r", 8, QUIET):
            pass

    def test_a_lock_held_by_a_killed_process_can_be_taken(self):
        code = ("import sys,time\nsys.path.insert(0,%r)\nimport kagari_mvi_lock as l\n"
                "with l.clone_held(sys.argv[1],'o__r',7,lambda _: None):\n print('held',flush=True)\n time.sleep(60)\n"
                % os.path.dirname(os.path.abspath(__file__)))
        child = subprocess.Popen([sys.executable, "-I", "-c", code, self.workdir], stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.wait)
        self.assertEqual(child.stdout.readline().strip(), "held")
        descriptor = os.open(lock.clone_lock_path(self.workdir, "o__r"), os.O_RDWR)
        self.addCleanup(os.close, descriptor)
        with self.assertRaises(OSError):
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        child.kill()
        child.wait()
        with mock.patch.object(lock, "CLONE_WAIT", 0.5), lock.clone_held(self.workdir, "o__r", 8, QUIET):
            pass

    def test_the_path_holds_only_the_repository(self):
        self.assertEqual(lock.clone_lock_path("/w", "o__r"), "/w/locks/o__r/clone.lock")
        for slug in ("..", "../x", "a/b", "", "/etc", ".hidden", "a\0b"):
            with self.subTest(slug=slug), self.assertRaises(ValueError):
                lock.clone_lock_path(self.workdir, slug)
        with self.assertRaises(ValueError):
            with lock.clone_held(self.workdir, "../x", 7, QUIET):
                pass
        self.assertEqual(os.listdir(self.workdir), [])

    def test_a_wait_over_one_second_is_logged_with_number_and_path(self):
        lines = []
        holder = threading.Thread(target=lambda: self._hold_for(1.3))
        holder.start()
        time.sleep(0.1)
        with lock.clone_held(self.workdir, "o__r", 8, lines.append):
            pass
        holder.join()
        path = lock.clone_lock_path(self.workdir, "o__r")
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("#8 waited ") and lines[0].endswith(path))
        quick = []
        with lock.clone_held(self.workdir, "o__r", 9, quick.append):
            pass
        self.assertEqual(quick, [])  # no wait: nothing logged

    def _hold_for(self, seconds):
        with lock.clone_held(self.workdir, "o__r", 7, QUIET):
            time.sleep(seconds)

    def test_a_single_prepare_runs_the_same_commands_in_the_same_order(self):
        runner = FakeRunner({})
        clone, worktree = self.prepare("o/r", 7, runner)
        self.assertEqual(clone, os.path.join(self.workdir, "repos", "o__r"))
        kinds = [next(k for k in ("clone", "for-each-ref", "prune", "add") if k in a) for a, _, _ in runner.calls
                 if any(k in a for k in ("clone", "for-each-ref", "prune", "add"))]
        self.assertEqual(kinds, ["clone", "for-each-ref", "prune", "add"])


if __name__ == "__main__":
    unittest.main()
