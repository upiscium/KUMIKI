"""Tests for the timer's per-host interval, `--interval` (#645)."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_host as host  # noqa: E402
import kagari_mvi_interval as interval  # noqa: E402
from test_kagari_mvi_host import FakeSystem  # noqa: E402


class IntervalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.sys, self.lines = FakeSystem(self.root), []

    def make(self, **kwargs):
        self.host = host.Host(self.root, run=self.sys, out=self.lines.append, **kwargs)
        return self.host

    def timer(self):
        with open(self.host.p(host.TIMER)) as handle:
            return handle.read()

    def receipt(self):
        with open(self.host.p(host.RECEIPT)) as handle:
            return json.load(handle)

    def test_without_interval_install_makes_the_same_10min_timer_as_before(self):
        self.make().install()
        self.assertIn("OnUnitInactiveSec=10min\n", self.timer())
        self.assertIn("OnBootSec=5min\n", self.timer())
        self.assertEqual(self.receipt()["interval"], 10)
        self.assertEqual(host.unit_texts()[host.TIMER], interval.timer_text(10))

    def test_install_interval_3_makes_a_3min_timer_and_records_it(self):
        self.make(interval=3).install()
        self.assertIn("OnUnitInactiveSec=3min\n", self.timer())
        self.assertIn("OnBootSec=5min\n", self.timer())  # not changed
        self.assertEqual(self.receipt()["interval"], 3)

    def test_reinstall_keeps_the_recorded_value_and_interval_changes_it(self):
        self.make(interval=3).install()
        self.make().reinstall()
        self.assertIn("OnUnitInactiveSec=3min\n", self.timer())
        self.assertEqual(self.receipt()["interval"], 3)
        self.make(interval=7).reinstall()
        self.assertIn("OnUnitInactiveSec=7min\n", self.timer())
        self.assertEqual(self.receipt()["interval"], 7)
        self.assertEqual(self.sys.children[-1][3:], ["--interval", "7"])

    def test_bad_values_are_refused_by_host_and_change_nothing(self):
        for value in (0, 61, -1, 3.5, "abc", True):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.make(interval=value)
        self.assertEqual(self.sys.calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.root, host.RECEIPT.lstrip("/"))))

    def test_bad_values_on_the_command_line_end_in_an_error_and_change_nothing(self):
        self.make(interval=3).install()
        before, calls = self.timer(), list(self.sys.calls)
        for command in ("install", "reinstall"):
            for value in ("0", "61", "3.5", "abc", ""):
                with self.subTest(command=command, value=value):
                    out = io.StringIO()
                    with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
                        try:
                            code = mvi.main([command, "--interval", value])
                        except SystemExit as stop:
                            code = stop.code
                    self.assertNotEqual(code, 0)
                    self.assertEqual(self.timer(), before)
                    self.assertEqual(self.sys.calls, calls)
        self.assertEqual(self.receipt()["interval"], 3)

    def test_check_args_looks_at_both_spellings(self):
        interval.check_args(["--interval", "60", "--kumiki-ref", "x"])
        interval.check_args(["--interval=1"])
        for args in (["--interval", "61"], ["--interval=0"], ["--interval", "3.5"], ["--interval"]):
            with self.assertRaises(ValueError):
                interval.check_args(args)

    def test_status_shows_the_interval(self):
        self.make(interval=3).install()
        self.lines.clear()
        self.make().status()
        self.assertIn("interval   3 min", self.lines)
        self.lines.clear()
        self.make(interval=9).status()  # an untouched timer keeps the receipt's value
        self.assertIn("interval   9 min", self.lines)
        os.remove(self.host.p(host.RECEIPT))
        self.lines.clear()
        self.make().status()
        self.assertIn("interval   10 min", self.lines)


if __name__ == "__main__":
    unittest.main()
