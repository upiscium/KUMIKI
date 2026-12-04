"""Tests for the host-wide slots (#436 stage 3a), with the real flock."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_consts as consts  # noqa: E402
import kagari_mvi_host as host  # noqa: E402
import kagari_mvi_lock as lock  # noqa: E402
import kagari_mvi_slots as slots  # noqa: E402
from kagari_mvi_testkit import FakeRunner, issue, labeled, edited  # noqa: E402
from test_kagari_mvi_host import FakeSystem  # noqa: E402

QUIET = lambda _: None  # noqa: E731


class SlotBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workdir = os.path.join(self.tmp.name, "work")
        self.config = os.path.join(self.tmp.name, "slots")

    def set_n(self, text):
        with open(self.config, "w") as handle:
            handle.write(text)

    def take(self, count, number=1):
        packed = slots.acquire(self.workdir, count, number, QUIET)
        if packed is not None:
            self.addCleanup(lambda: os.path.exists("/proc/self/fd/%d" % packed[0]) and os.close(packed[0]))
        return packed

    def routes(self, numbers=(7, 8, 9)):
        routes = {("GET", "repos/o/r/issues?"): [
            issue(n, [mvi.APPROVED], created="2026-11-0%dT00:00:00Z" % n) for n in numbers],
            ("GET", "repos/o/r/pulls?"): [{"number": 70, "html_url": "u"}],
            ("GET", "repos/o/r/labels"): [], ("POST", "graphql"): edited(None)}
        for n in numbers:
            routes[("GET", "repos/o/r/issues/%d/timeline" % n)] = [labeled("upiscium")]
        return routes

    def worker(self, runner, log=QUIET):
        worker = mvi.Worker("o/r", run=runner, log=log)
        worker.slots_path = self.config
        return worker

    def issue_free(self, number):
        descriptor = lock.acquire(self.workdir, "o__r", number, QUIET)
        if descriptor is not None:
            os.close(descriptor)
        return descriptor is not None


class SlotLockTest(SlotBase):
    def test_with_n_2_the_third_acquire_fails_at_once_and_a_release_frees_one(self):
        first, second = self.take(2), self.take(2)
        self.assertEqual((first[1], second[1]), (1, 2))
        self.assertIsNone(self.take(2))  # no waiting
        os.close(first[0])
        again = self.take(2)
        self.assertEqual(again[1], 1)

    def test_a_slot_held_by_a_killed_process_can_be_taken_again(self):
        code = ("import sys,time\nsys.path.insert(0,%r)\nimport kagari_mvi_slots as s\n"
                "d=s.acquire(sys.argv[1],1,7,lambda _: None)\nprint('held' if d else 'no',flush=True)\n"
                "time.sleep(60)\n" % HERE)
        child = subprocess.Popen([sys.executable, "-I", "-c", code, self.workdir], stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.wait)
        self.assertEqual(child.stdout.readline().strip(), "held")
        self.assertIsNone(self.take(1))  # the child holds the only slot
        child.kill()  # SIGKILL
        child.wait()
        self.assertIsNotNone(self.take(1))

    def test_the_directories_are_private_and_the_slot_files_are_not_readable_by_others(self):
        self.take(2)
        for folder in (os.path.join(self.workdir, "locks"), slots.slots_dir(self.workdir)):
            self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        for name in ("slot-1",):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(slots.slots_dir(self.workdir), name)).st_mode) & 0o077, 0)

    def test_acquire_and_release_are_logged_with_numbers_only(self):
        lines = []
        packed = slots.acquire(self.workdir, 1, 7, lines.append)
        slots.release(packed, 7, lines.append)
        self.assertEqual(lines, ["#7 slot 1 acquired", "#7 slot 1 released"])

    def test_the_count_is_read_from_the_file_and_a_bad_file_means_1_with_the_reason(self):
        self.set_n("3\n")
        lines = []
        self.assertEqual(slots.read_slots(self.config, lines.append), 3)
        self.assertEqual(lines, [])
        for text in (None, "", "\n", "abc", "2.5", "0", str(consts.MAX_SLOTS + 1), "-1", "２"):
            with self.subTest(text=text):
                if text is None:
                    if os.path.exists(self.config):
                        os.remove(self.config)
                else:
                    self.set_n(text)
                lines = []
                self.assertEqual(slots.read_slots(self.config, lines.append), 1)
                self.assertEqual(len(lines), 1)
                self.assertIn("using 1", lines[0])


class SlotWorkerTest(SlotBase):
    def test_with_n_2_and_two_slots_held_run_once_ends_with_no_free_slot_and_touches_no_label(self):
        self.set_n("2\n")
        self.take(2), self.take(2)
        lines, runner = [], FakeRunner(self.routes())
        worker = self.worker(runner, lines.append)
        self.assertEqual(worker.run_once(["upiscium"], self.workdir), 0)
        self.assertIsNone(worker.selected)
        self.assertTrue(any("no free slot" in line for line in lines))
        self.assertEqual((runner.added_labels(), runner.removed_labels()), ([], []))
        self.assertFalse(runner.api_calls("POST", "repos/o/r/issues/"))
        self.assertTrue(self.issue_free(7))  # the Issue lock was let go

    def test_review_once_also_ends_with_no_free_slot(self):
        from kagari_mvi_testkit import REVIEW_BODY
        self.set_n("1\n")
        self.take(1)
        one = issue(7, [mvi.APPROVED, mvi.IMPLEMENTED])
        one["body"] = REVIEW_BODY
        lines, runner = [], FakeRunner({("GET", "repos/o/r/issues?"): [one]})
        self.assertEqual(self.worker(runner, lines.append).review_once(self.workdir), 0)
        self.assertTrue(any("no free slot" in line for line in lines))
        self.assertEqual(runner.added_labels(), [])
        self.assertTrue(self.issue_free(7))

    def test_the_slot_is_held_while_processing_and_released_after_an_exception(self):
        self.set_n("1\n")
        seen = []

        def call(args, cwd=None, input=None, timeout=None):
            if "pulls?" in " ".join(args):
                seen.append(self.take(1) is None)  # while the Issue is processed
                raise RuntimeError("boom")
            return runner(args, cwd=cwd, input=input, timeout=timeout)

        runner = FakeRunner(self.routes((7,)))
        self.assertEqual(self.worker(call).run_once(["upiscium"], self.workdir), 1)
        self.assertEqual(seen, [True])
        self.assertIsNotNone(self.take(1))
        self.assertTrue(self.issue_free(7))

    def test_the_slot_is_released_when_the_run_raises_out_of_run_once(self):
        self.set_n("1\n")

        def call(args, cwd=None, input=None, timeout=None):
            if "labels" in " ".join(args) and "POST" in args:
                raise KeyboardInterrupt
            return runner(args, cwd=cwd, input=input, timeout=timeout)

        runner = FakeRunner(self.routes((7,)))
        with self.assertRaises(KeyboardInterrupt):
            self.worker(call).run_once(["upiscium"], self.workdir)
        self.assertIsNotNone(self.take(1))

    def test_with_n_1_and_no_file_one_issue_is_handled_as_before(self):
        runner = FakeRunner(self.routes())  # no slots file: N=1
        lines = []
        worker = self.worker(runner, lines.append)
        self.assertEqual((worker.run_once(["upiscium"], self.workdir), worker.selected), (1, 7))
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.BLOCKED])
        self.assertTrue(any("reason" in line or "slots:" in line for line in lines))  # the missing file is logged
        self.assertIsNotNone(self.take(1))  # released after the run
        self.assertEqual(sorted(os.listdir(slots.slots_dir(self.workdir))), ["slot-1"])  # never a second slot

    def test_cleanup_once_takes_no_slot(self):
        runner = FakeRunner({("GET", "repos/o/r/pulls?"): [], ("GET", "repos/o/r/issues?"): []})
        runner.outputs = {"branch --list": "\n"}
        os.makedirs(os.path.join(self.workdir, "repos", "o__r", ".git"))
        self.set_n("1\n")
        self.take(1)  # the only slot is held: cleanup must still run
        worker = self.worker(runner)
        self.assertEqual(worker.cleanup_once(self.workdir), 0)
        self.assertEqual(sorted(os.listdir(slots.slots_dir(self.workdir))), ["slot-1"])
        self.assertTrue(runner.calls)  # it did work


class SlotHostTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.sys, self.lines = FakeSystem(self.root), []

    def make(self, **kwargs):
        self.host = host.Host(self.root, run=self.sys, out=self.lines.append, **kwargs)
        return self.host

    def receipt(self):
        with open(self.host.p(host.RECEIPT)) as handle:
            return json.load(handle)

    def test_install_slots_3_writes_the_file_and_the_receipt_and_status_shows_n(self):
        self.make(slots=3).install()
        with open(self.host.p(host.SLOTS)) as handle:
            self.assertEqual(handle.read(), "3\n")
        self.assertIn("conf:" + host.SLOTS, self.receipt()["items"])
        self.assertEqual(self.receipt()["slots"], 3)
        self.lines.clear()
        self.make().status()
        self.assertIn("slots      N=3", self.lines)
        self.assertIn("ok         conf:" + host.SLOTS, self.lines)

    def test_the_default_is_1(self):
        self.make().install()
        with open(self.host.p(host.SLOTS)) as handle:
            self.assertEqual(handle.read(), "1\n")

    def test_status_reports_a_file_that_differs_from_the_receipt(self):
        self.make(slots=3).install()
        with open(self.host.p(host.SLOTS), "w") as handle:
            handle.write("5\n")
        self.lines.clear()
        self.make().status()
        self.assertIn("slots      N=5", self.lines)
        self.assertTrue(any("holds 5 but the receipt recorded 3" in line for line in self.lines))
        self.assertIn("modified   conf:" + host.SLOTS, self.lines)

    def test_reinstall_keeps_n_and_slots_changes_it(self):
        self.make(slots=3).install()
        self.make().reinstall()
        with open(self.host.p(host.SLOTS)) as handle:
            self.assertEqual(handle.read(), "3\n")
        self.assertEqual(self.receipt()["slots"], 3)
        self.make(slots=2).reinstall()
        with open(self.host.p(host.SLOTS)) as handle:
            self.assertEqual(handle.read(), "2\n")
        self.assertEqual(self.receipt()["slots"], 2)

    def test_uninstall_removes_the_file_without_purge(self):
        self.make(slots=3).install()
        self.make().uninstall()
        self.assertFalse(os.path.exists(self.host.p(host.SLOTS)))
        self.assertNotIn("conf:" + host.SLOTS, self.receipt()["items"])

    def test_a_bad_slots_value_is_refused(self):
        for value in (0, consts.MAX_SLOTS + 1, -1):
            with self.assertRaises(ValueError):
                self.make(slots=value)


if __name__ == "__main__":
    unittest.main()
