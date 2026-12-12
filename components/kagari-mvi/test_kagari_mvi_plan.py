"""#646: `plan=N[,N]` in a target row reaches orientation-once as `--plan-issue N`; register writes it."""
import os
import tempfile
import unittest

import kagari_mvi as mvi
import kagari_mvi_service as service
import kagari_mvi_targets as targets
import test_kagari_mvi_workers as base
from kagari_mvi_exec import CommandError


def orientation(calls, repo):
    return [c for c in calls if c.startswith("orientation-once --repo %s " % repo)]


class PlanInTheServiceTest(unittest.TestCase):
    setUp = base.ServiceRunTest.setUp
    run_service = base.ServiceRunTest.run_service

    def test_plan_is_passed_in_order_and_a_row_without_plan_is_unchanged(self):
        code, calls, err = self.run_service("a/x alice 1 plan=628\nb/y bob 2 plan=1,2\nc/z carol\n")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(orientation(calls, "a/x"), ["orientation-once --repo a/x --out-dir %s --plan-issue 628" % service.ORIENTATION_DIR])
        self.assertTrue(orientation(calls, "b/y")[0].endswith("--plan-issue 1 --plan-issue 2"))
        self.assertEqual(orientation(calls, "c/z"), ["orientation-once --repo c/z --out-dir %s" % service.ORIENTATION_DIR])
        self.assertEqual(sum(c.startswith("start work-once --repo b/y") for c in calls), 2)

    def test_workers_may_be_omitted_before_plan(self):
        code, calls, err = self.run_service("a/x alice plan=628\n")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(sum(c.startswith("start work-once") for c in calls), 1)
        self.assertTrue(orientation(calls, "a/x")[0].endswith("--plan-issue 628"))
        self.assertEqual(service.workers_of(targets.entry("a/x alice plan=628")), 1)
        self.assertEqual(service.plans_of(targets.entry("a/x alice 2 plan=3,4")), [3, 4])
        self.assertEqual(service.workers_of(targets.entry("a/x alice 2 plan=3,4")), 2)

    def test_a_malformed_plan_is_logged_and_never_stops_work_once(self):
        marker = os.path.join(self.root, "pwned")
        for value in ("plan=", "plan=0", "plan=a", "plan=1,2,3,4,5,6", "plan=1;touch %s" % marker, "plan=1,", "plan=01",
                      "plan=$(touch %s)" % marker, "plan=1&touch%%20%s" % marker):
            with self.subTest(value=value):
                listing = "a/x alice 1 %s\n" % value if " " not in value else "a/x alice 1 %s\n" % value.replace(" ", "")
                code, calls, err = self.run_service(listing)
                self.assertEqual(code, 0, err)
                self.assertIn("invalid plan=, orientation-once runs without --plan-issue: a/x", err)
                self.assertEqual(sum(c.startswith("end work-once") for c in calls), 1)
                self.assertEqual(orientation(calls, "a/x"), ["orientation-once --repo a/x --out-dir %s" % service.ORIENTATION_DIR])
                self.assertFalse(os.path.exists(marker))
                self.assertIsNone(service.plans_of(targets.entry(listing)))
        code, calls, err = self.run_service("a/x alice plan=;touch%s\n" % marker)  # also without WORKERS
        self.assertEqual((code, len(orientation(calls, "a/x"))), (0, 1))
        self.assertFalse(os.path.exists(marker))


class RegisterPlanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.out = []

    def reg(self, **kw):  # a missing settings file is a 404
        def runner(argv, **_):
            raise CommandError(argv, 1, "HTTP 404")
        return targets.register("o/r", ["alice"], root=self.root, run=runner, out=self.out.append, **kw)

    def rows(self):
        return targets.read_lines(os.path.join(self.root, "etc/kagari-mvi/targets"))

    def test_register_writes_plan_and_a_rerun_replaces_it(self):
        self.reg(workers=2, plans=[628, 630])
        self.assertEqual(self.rows(), ["o/r alice 2 plan=628,630"])
        self.reg(workers=2, plans=[7])
        self.assertEqual(self.rows(), ["o/r alice 2 plan=7"])
        self.reg(workers=2)  # no --plan-issue: the row stays
        self.assertEqual(self.rows(), ["o/r alice 2 plan=7"])

    def test_without_workers_and_bad_values(self):
        self.reg(plans=[628])
        self.assertEqual(self.rows(), ["o/r alice plan=628"])
        for bad in ([0], [1, 2, 3, 4, 5, 6], [-1]):
            with self.assertRaises(ValueError):
                self.reg(plans=bad)
        self.assertEqual(self.rows(), ["o/r alice plan=628"])

    def test_the_cli_collects_repeated_plan_issue(self):
        args = mvi.parse_args(["register", "o/r", "--plan-issue", "628", "--plan-issue", "630"])
        self.assertEqual(args.plan_issue, [628, 630])


if __name__ == "__main__":
    unittest.main()
