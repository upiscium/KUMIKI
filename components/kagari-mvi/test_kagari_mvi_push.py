"""Tests for the push stage (#596): check the remote before one retry, and the push lock (real flock)."""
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
import kagari_mvi_push as push  # noqa: E402
from kagari_mvi_testkit import FakeRunner  # noqa: E402
from test_kagari_mvi_run import RunOnceTest  # noqa: E402

QUIET = lambda _: None  # noqa: E731
REF = "refs/heads/kagari/issue-7"
LOCAL = "a" * 40


class ScriptedRunner(FakeRunner):
    """Push fails `push_failures` times; ls-remote answers `remote` (or fails)."""

    def __init__(self, routes, push_failures, remote="", ls_fails=False):
        super().__init__(routes)
        self.push_failures, self.remote, self.ls_fails = push_failures, remote, ls_fails

    def __call__(self, args, cwd=None, input=None, timeout=None):
        if "push" in args and args[0] == "git":
            self.calls.append((list(args), cwd, input))
            if self.push_failures > 0:
                self.push_failures -= 1
                raise mvi.CommandError(args, 1, "! [remote rejected] kagari/issue-7 (failed)")
            return ""
        if "ls-remote" in args:
            self.calls.append((list(args), cwd, input))
            if self.ls_fails:
                raise mvi.CommandError(args, 128, "fatal: unable to access")
            return "%s\t%s\n" % (self.remote, REF) if self.remote else ""
        if "rev-parse" in args and REF in args:
            self.calls.append((list(args), cwd, input))
            return LOCAL + "\n"
        return super().__call__(args, cwd, input, timeout)

    def count(self, word):
        return sum(1 for a, _, _ in self.calls if a[0] == "git" and word in a)


class PushStageTest(unittest.TestCase):
    def setUp(self):
        self.case = RunOnceTest()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(push.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def run_push(self, runner, lines=None):
        worker = mvi.Worker("o/r", run=runner, log=(lines.append if lines is not None else QUIET))
        push.push_branch(worker, self.tmp.name, "/clone", 7)

    def blocked(self, runner):
        with self.assertRaises(mvi.Blocked) as caught:
            self.run_push(runner)
        return caught.exception

    def test_one_retry_when_the_branch_is_absent_then_success(self):
        runner, lines = ScriptedRunner({}, 1), []
        self.run_push(runner, lines)
        self.assertEqual((runner.count("push"), runner.count("ls-remote")), (2, 1))
        self.sleep.assert_called_once_with(push.PUSH_RETRY_WAIT)
        self.assertEqual(push.PUSH_RETRY_WAIT, 2.0)
        self.assertTrue(any("retrying once" in line and "#7" in line and REF in line for line in lines))
        self.assertFalse(any("rejected" in line for line in lines))

    def test_same_tip_on_the_remote_counts_as_pushed_without_retry(self):
        runner, lines = ScriptedRunner({}, 1, remote=LOCAL), []
        self.run_push(runner, lines)
        self.assertEqual(runner.count("push"), 1)
        self.sleep.assert_not_called()
        self.assertTrue(any("treating it as pushed" in line and "#7" in line for line in lines))

    def test_a_different_tip_blocks_human_decision_without_retry_or_force(self):
        runner = ScriptedRunner({}, 5, remote="b" * 40)
        error = self.blocked(runner)
        self.assertEqual(mvi.classify("push", error)[0], "HUMAN_DECISION")
        self.assertEqual(runner.count("push"), 1)
        self.assertFalse(any("--force" in a or "-f" in a or "--force-with-lease" in a for a, _, _ in runner.calls))
        self.sleep.assert_not_called()

    def test_a_failed_retry_blocks_operationally_with_the_first_failure_and_one_retry(self):
        runner = ScriptedRunner({}, 5)
        error = self.blocked(runner)
        self.assertEqual(mvi.classify("push", error)[0], "OPERATIONAL")
        self.assertIn("remote rejected", str(error))
        self.assertIn("First failure", str(error))
        self.assertEqual((runner.count("push"), runner.count("ls-remote")), (2, 1))

    def test_a_failing_ls_remote_blocks_operationally_without_retry(self):
        runner = ScriptedRunner({}, 5, ls_fails=True)
        error = self.blocked(runner)
        self.assertEqual(mvi.classify("push", error)[0], "OPERATIONAL")
        self.assertEqual(runner.count("push"), 1)
        self.sleep.assert_not_called()

    def test_remote_rejected_alone_is_classified_operational(self):
        error = mvi.CommandError(["git", "push"], 1, "! [remote rejected] x (failed)")
        self.assertEqual(mvi.classify("push", error)[0], "OPERATIONAL")

    def test_a_successful_push_runs_one_command_and_no_check(self):
        runner = ScriptedRunner({}, 0)
        self.run_push(runner)
        self.assertEqual((runner.count("push"), runner.count("ls-remote")), (1, 0))
        self.sleep.assert_not_called()

    def test_run_once_goes_on_to_the_draft_pr_after_a_retry(self):
        runner = ScriptedRunner(self.case.routes(), 1)
        self.assertEqual(self.case.run_worker(runner, self.tmp.name), 0)
        self.assertTrue(runner.api_calls("POST", "repos/o/r/pulls"))
        self.assertEqual(runner.count("push"), 2)

    def test_the_orphan_delete_push_is_unchanged(self):
        runner = FakeRunner({}, outputs={"for-each-ref": "refs/remotes/origin/kagari/issue-7",
                                         "log --format": "kagari-mvi: implement #7"})
        mvi.Worker("o/r", run=runner, log=QUIET).prepare_worktree(self.tmp.name, 7, "main")
        deletes = [a for a, _, _ in runner.calls if "push" in a]
        self.assertEqual(len(deletes), 1)
        self.assertEqual(deletes[0][-2:], ["--delete", "kagari/issue-7"])
        self.assertNotIn("ls-remote", " ".join(" ".join(a) for a, _, _ in runner.calls))


class PushLockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workdir = self.tmp.name

    def test_two_pushes_of_one_repository_are_serialised(self):
        spans = []

        def push_once(number):
            with lock.push_held(self.workdir, "o__r", number, QUIET):
                start = time.monotonic()
                time.sleep(0.3)
                spans.append((start, time.monotonic()))
        threads = [threading.Thread(target=push_once, args=(n,)) for n in (7, 8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        first, second = sorted(spans)
        self.assertGreaterEqual(second[0], first[1])

    def test_another_repository_is_not_made_to_wait(self):
        with lock.push_held(self.workdir, "o__r", 7, QUIET):
            started = time.monotonic()
            with lock.push_held(self.workdir, "o__other", 8, QUIET):
                pass
            self.assertLess(time.monotonic() - started, 1.0)

    def test_push_and_clone_locks_are_independent(self):
        with lock.clone_held(self.workdir, "o__r", 7, QUIET), lock.push_held(self.workdir, "o__r", 8, QUIET):
            pass

    def test_the_lock_is_released_after_an_exception(self):
        with self.assertRaises(RuntimeError), lock.push_held(self.workdir, "o__r", 7, QUIET):
            raise RuntimeError("boom")
        with mock.patch.object(lock, "PUSH_WAIT", 0.3), lock.push_held(self.workdir, "o__r", 8, QUIET):
            pass

    def test_the_lock_is_released_after_kill_9(self):
        code = ("import sys,time\nsys.path.insert(0,%r)\nimport kagari_mvi_lock as l\n"
                "with l.push_held(sys.argv[1],'o__r',7,lambda _: None):\n print('held',flush=True)\n time.sleep(60)\n"
                % os.path.dirname(os.path.abspath(__file__)))
        child = subprocess.Popen([sys.executable, "-I", "-c", code, self.workdir], stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.wait)
        self.assertEqual(child.stdout.readline().strip(), "held")
        descriptor = os.open(lock.push_lock_path(self.workdir, "o__r"), os.O_RDWR)
        self.addCleanup(os.close, descriptor)
        with self.assertRaises(OSError):
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        child.kill()
        child.wait()
        with mock.patch.object(lock, "PUSH_WAIT", 0.5), lock.push_held(self.workdir, "o__r", 8, QUIET):
            pass

    def test_a_wait_over_the_limit_blocks_operationally(self):
        with lock.push_held(self.workdir, "o__r", 7, QUIET), mock.patch.object(lock, "PUSH_WAIT", 0.2):
            with self.assertRaises(mvi.Blocked) as caught:
                with lock.push_held(self.workdir, "o__r", 8, QUIET):
                    pass
        self.assertEqual(mvi.classify("push", caught.exception)[0], "OPERATIONAL")

    def test_the_path_is_private_and_holds_only_the_repository(self):
        self.assertEqual(lock.push_lock_path("/w", "o__r"), "/w/locks/o__r/push.lock")
        with self.assertRaises(ValueError):
            lock.push_lock_path("/w", "../x")
        with lock.push_held(self.workdir, "o__r", 7, QUIET):
            pass
        self.assertEqual(os.stat(os.path.dirname(lock.push_lock_path(self.workdir, "o__r"))).st_mode & 0o7777, 0o700)

    def test_a_wait_over_one_second_is_logged(self):
        lines = []
        holder = threading.Thread(target=lambda: self._hold(1.3))
        holder.start()
        time.sleep(0.1)
        with lock.push_held(self.workdir, "o__r", 8, lines.append):
            pass
        holder.join()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("#8 waited ") and "push lock" in lines[0])

    def _hold(self, seconds):
        with lock.push_held(self.workdir, "o__r", 7, QUIET):
            time.sleep(seconds)


if __name__ == "__main__":
    unittest.main()
