"""Tests for the per-Issue host-local locks (#436 stage 2), with the real flock."""
import os
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_lock as lock  # noqa: E402
from kagari_mvi_testkit import REVIEW_BODY, FakeRunner, issue, labeled, edited  # noqa: E402

QUIET = lambda _: None  # noqa: E731


class LockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workdir = self.tmp.name

    def hold(self, number, slug="o__r"):
        descriptor = lock.acquire(self.workdir, slug, number, QUIET)
        self.assertIsNotNone(descriptor)
        self.addCleanup(lambda: os.path.exists("/proc/self/fd/%d" % descriptor) and os.close(descriptor))
        return descriptor

    def test_a_second_acquire_fails_at_once_and_works_after_release(self):
        first = self.hold(7)
        self.assertIsNone(lock.acquire(self.workdir, "o__r", 7, QUIET))  # no waiting
        other = lock.acquire(self.workdir, "o__r", 8, QUIET)
        self.assertIsNotNone(other)  # another Issue is independent
        os.close(other)
        os.close(first)
        again = lock.acquire(self.workdir, "o__r", 7, QUIET)
        self.assertIsNotNone(again)
        os.close(again)

    def test_the_lock_is_released_when_the_block_raises(self):
        with self.assertRaises(RuntimeError):
            with lock.held(self.workdir, "o__r", 7, QUIET) as taken:
                self.assertTrue(taken)
                raise RuntimeError("boom")
        with lock.held(self.workdir, "o__r", 7, QUIET) as taken:
            self.assertTrue(taken)

    def test_acquire_and_release_are_logged_with_number_and_path_only(self):
        lines = []
        with lock.held(self.workdir, "o__r", 7, lines.append):
            pass
        path = lock.lock_path(self.workdir, "o__r", 7)
        self.assertEqual(lines, ["#7 lock acquired: " + path, "#7 lock released: " + path])

    def test_a_killed_process_leaves_no_lock_behind(self):
        code = ("import sys,time\nsys.path.insert(0,%r)\nimport kagari_mvi_lock as l\n"
                "d=l.acquire(sys.argv[1],'o__r',7,lambda _: None)\nprint('held' if d is not None else 'no',flush=True)\n"
                "time.sleep(60)\n" % os.path.dirname(os.path.abspath(__file__)))
        child = subprocess.Popen([sys.executable, "-I", "-c", code, self.workdir], stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.wait)
        self.assertEqual(child.stdout.readline().strip(), "held")
        self.assertIsNone(lock.acquire(self.workdir, "o__r", 7, QUIET))  # the child holds it
        child.kill()  # SIGKILL
        child.wait()
        again = lock.acquire(self.workdir, "o__r", 7, QUIET)
        self.assertIsNotNone(again)
        os.close(again)

    def test_the_directories_are_private_and_owned_by_the_runner(self):
        old = os.umask(0)  # even a loose umask must not widen them
        self.addCleanup(os.umask, old)
        self.hold(7)
        for folder in (os.path.join(self.workdir, "locks"), os.path.join(self.workdir, "locks", "o__r")):
            info = os.stat(folder)
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o700)
            self.assertEqual(info.st_uid, os.getuid())
        path = lock.lock_path(self.workdir, "o__r", 7)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode) & 0o077, 0)

    def test_a_loose_existing_directory_is_tightened(self):
        os.makedirs(os.path.join(self.workdir, "locks", "o__r"), mode=0o777)
        os.chmod(os.path.join(self.workdir, "locks"), 0o755)
        self.hold(7)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.workdir, "locks")).st_mode), 0o700)

    def test_the_path_holds_only_the_repository_and_the_number(self):
        self.assertEqual(lock.lock_path("/w", "o__r", 7), "/w/locks/o__r/issue-7.lock")
        for slug in ("..", "../x", "..__x/..", "a/b", "", "/etc", ".hidden", "a\0b"):
            with self.subTest(slug=slug), self.assertRaises(ValueError):
                lock.lock_path(self.workdir, slug, 7)
        with self.assertRaises(ValueError):
            lock.lock_path(self.workdir, "o__r", "7/../x")

    def test_a_repository_with_dot_dot_stays_inside_the_locks_directory(self):
        for repo in ("../..", "../x", "a/../b", "o/../../r"):
            slug = repo.replace("/", "__")  # as Worker builds it
            with self.subTest(repo=repo):
                try:
                    with lock.held(self.workdir, slug, 7, QUIET):
                        pass
                except ValueError:  # refused outright
                    pass
        locks = os.path.realpath(os.path.join(self.workdir, "locks"))
        for root, _, files in os.walk(self.workdir):
            self.assertTrue(os.path.realpath(root).startswith(os.path.realpath(self.workdir)))
            for name in files:
                self.assertTrue(os.path.realpath(os.path.join(root, name)).startswith(locks + os.sep))
        self.assertEqual(sorted(os.listdir(self.workdir)), ["locks"])

    def test_a_symlinked_lock_file_is_not_followed(self):
        path = lock.lock_path(self.workdir, "o__r", 7)
        lock.ensure_private_dirs(path)
        target = os.path.join(self.workdir, "victim")
        os.symlink(target, path)
        with self.assertRaises((OSError, ValueError)):
            lock.acquire(self.workdir, "o__r", 7, QUIET)
        self.assertFalse(os.path.exists(target))


class WorkerLockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workdir = self.tmp.name

    def routes(self, numbers=(7, 8)):
        routes = {("GET", "repos/o/r/issues?"): [
            issue(n, [mvi.APPROVED], created="2026-11-0%dT00:00:00Z" % n) for n in numbers],
            ("GET", "repos/o/r/pulls?"): [{"number": 70, "html_url": "u"}],  # an existing PR: a short run
            ("GET", "repos/o/r/labels"): [], ("POST", "graphql"): edited(None)}
        for n in numbers:
            routes[("GET", "repos/o/r/issues/%d/timeline" % n)] = [labeled("upiscium")]
        return routes

    def hold(self, *numbers):
        for number in numbers:
            descriptor = lock.acquire(self.workdir, "o__r", number, QUIET)
            self.assertIsNotNone(descriptor)
            self.addCleanup(os.close, descriptor)

    def run_once(self, runner):
        worker = mvi.Worker("o/r", run=runner, log=QUIET)
        return worker, worker.run_once(["upiscium"], self.workdir)

    def free(self, number):
        descriptor = lock.acquire(self.workdir, "o__r", number, QUIET)
        if descriptor is not None:
            os.close(descriptor)
        return descriptor is not None

    def test_without_a_lock_the_oldest_issue_is_taken(self):
        runner = FakeRunner(self.routes())
        worker, code = self.run_once(runner)
        self.assertEqual((code, worker.selected), (1, 7))  # 1: blocked by the existing PR, as before
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.BLOCKED])

    def test_a_locked_oldest_issue_gives_way_to_the_next(self):
        self.hold(7)
        runner = FakeRunner(self.routes())
        worker, _ = self.run_once(runner)
        self.assertEqual(worker.selected, 8)
        self.assertEqual(runner.api_calls("POST", "repos/o/r/issues/8/labels")[0]["labels"], [mvi.RUNNING])
        self.assertFalse(runner.api_calls("POST", "repos/o/r/issues/7/"))

    def test_when_every_candidate_is_locked_there_is_nothing_to_do_and_the_exit_code_is_0(self):
        self.hold(7, 8)
        runner = FakeRunner(self.routes())
        worker, code = self.run_once(runner)
        self.assertEqual((code, worker.selected), (0, None))
        self.assertEqual((runner.added_labels(), runner.removed_labels()), ([], []))
        self.assertFalse(runner.api_calls("POST", "repos/o/r/issues/"))

    def test_the_lock_is_held_while_processing_and_released_after_an_exception(self):
        seen = []

        def call(args, cwd=None, input=None, timeout=None):
            if "pulls?" in " ".join(args):
                seen.append(self.free(7))  # while the Issue is processed
                raise RuntimeError("boom")
            return runner(args, cwd=cwd, input=input, timeout=timeout)

        runner = FakeRunner(self.routes((7,)))
        worker = mvi.Worker("o/r", run=call, log=QUIET)
        self.assertEqual(worker.run_once(["upiscium"], self.workdir), 1)
        self.assertEqual(seen, [False])
        self.assertTrue(self.free(7))

    def test_the_lock_is_released_when_the_run_raises_out_of_run_once(self):
        def call(args, cwd=None, input=None, timeout=None):
            if "labels" in " ".join(args) and "POST" in args:
                raise KeyboardInterrupt
            return runner(args, cwd=cwd, input=input, timeout=timeout)

        runner = FakeRunner(self.routes((7,)))
        with self.assertRaises(KeyboardInterrupt):
            mvi.Worker("o/r", run=call, log=QUIET).run_once(["upiscium"], self.workdir)
        self.assertTrue(self.free(7))

    def test_review_once_skips_a_locked_issue(self):
        def review(*held):
            implemented = []
            for n in (7, 8):
                one = issue(n, [mvi.APPROVED, mvi.IMPLEMENTED], created="2026-11-0%dT00:00:00Z" % n)
                one["body"] = REVIEW_BODY
                implemented.append(one)
            runner = FakeRunner({("GET", "repos/o/r/issues?"): implemented, ("GET", "repos/o/r/pulls?"): []})
            code = mvi.Worker("o/r", run=runner, log=QUIET).review_once(self.workdir)
            return code, [b["labels"] for b in runner.api_calls("POST", "repos/o/r/issues/8/labels")], runner

        self.hold(7)
        code, labels, runner = review()
        self.assertEqual(labels[0], [mvi.RUNNING])  # #8 taken, no PR found: blocked
        self.assertFalse(runner.api_calls("POST", "repos/o/r/issues/7/"))
        self.hold(8)
        code, labels, runner = review()
        self.assertEqual((code, labels, runner.added_labels()), (0, [], []))
        self.assertTrue(self.free(7) is False and self.free(8) is False)  # still held by the test

    def test_run_once_and_review_once_do_not_overlap_on_one_issue(self):
        self.hold(7)
        implemented = issue(7, [mvi.APPROVED, mvi.IMPLEMENTED])
        implemented["body"] = REVIEW_BODY
        runner = FakeRunner({("GET", "repos/o/r/issues?"): [implemented]})
        self.assertEqual(mvi.Worker("o/r", run=runner, log=QUIET).review_once(self.workdir), 0)
        self.assertEqual(runner.added_labels(), [])


if __name__ == "__main__":
    unittest.main()
