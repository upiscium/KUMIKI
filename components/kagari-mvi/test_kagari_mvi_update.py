import json
import os
import unittest
from unittest import mock

import kagari_mvi as mvi
import kagari_mvi_host as host
import kagari_mvi_update as update
from test_kagari_mvi_host import HostBase

CHECKOUT_ITEM = "checkout:" + host.CHECKOUT


class ReinstallNewCodeTest(HostBase):
    def pin(self):
        with open(self.path(host.RECEIPT)) as handle:
            return json.load(handle)["kumiki_ref"]

    def test_the_rest_of_install_is_run_by_the_new_checkouts_code_in_another_process(self):  # AC1
        self.host.install()
        self.assertEqual(self.host.reinstall(), 0)
        script = os.path.join(self.path(host.CHECKOUT), "components/kagari-mvi/kagari_mvi.py")
        self.assertEqual(self.sys.children, [["python3", script, "install"]])
        self.assertTrue(os.path.exists(self.path(host.SERVICE)))

    def test_arguments_the_old_code_does_not_know_reach_the_new_code_unchanged(self):  # AC2
        self.host.install()
        args = ["--kumiki-ref", "v2", "--slots", "3", "--from-the-future", "x"]
        self.assertEqual(self.host.reinstall(args), 0)
        self.assertEqual(self.sys.children[-1][3:], args)
        self.assertEqual(self.read(host.SLOTS), "3\n")  # the child (new code) made N=3
        self.assertEqual(update.split_args(["--kumiki-ref=v9", "--slots", "3", "--z"]),
                         ("v9", ["--kumiki-ref=v9", "--slots", "3", "--z"]))

    def test_cli_does_not_parse_the_arguments_before_passing_them(self):  # AC2
        with mock.patch.object(update, "reinstall", return_value=0) as run:
            self.assertEqual(mvi.main(["reinstall", "--kumiki-ref", "v2", "--slots", "3", "--new-flag"]), 0)
        self.assertEqual(run.call_args[0][0].kumiki_ref, "v2")
        self.assertEqual(run.call_args[0][1], ["--kumiki-ref", "v2", "--slots", "3", "--new-flag"])

    def test_no_new_checkout_stops_after_uninstall_and_keeps_the_receipts_revision(self):  # AC3
        self.make_with("v1")
        self.host.install()
        self.make_with("v2")
        self.sys.fail_on = ("git", "v2")  # the checkout of the revision fails
        self.assertEqual(self.host.reinstall(["--kumiki-ref", "v2"]), 1)
        self.assertEqual(self.sys.children, [])
        self.assertFalse(os.path.exists(self.path(host.SERVICE)))
        self.assertFalse(os.path.exists(self.path(host.CHECKOUT)))
        self.assertEqual(self.pin(), "v1")
        self.assertTrue(any("could not get the new checkout" in line for line in self.lines))

    def test_new_code_that_fails_stops_after_uninstall_and_keeps_the_receipts_revision(self):  # AC3
        self.make_with("v1")
        self.host.install()
        self.make_with("v2")
        self.sys.child_fails = True
        self.assertEqual(self.host.reinstall(["--kumiki-ref", "v2"]), 1)
        self.assertEqual(len(self.sys.children), 1)
        self.assertFalse(os.path.exists(self.path(host.SERVICE)))
        self.assertFalse(os.path.exists(self.path(host.CHECKOUT)))
        self.assertEqual(self.pin(), "v1")
        self.assertTrue(any("install failed" in line for line in self.lines))

    def make_with(self, ref):
        self.host = host.Host(self.root, run=self.sys, out=self.lines.append, kumiki_ref=ref)


class StatusTemplateTest(HostBase):
    def test_status_diagnoses_a_unit_that_differs_from_the_installed_versions_template(self):  # AC4
        self.host.install()
        self.lines.clear()
        self.host.status()
        self.assertFalse(any("template" in line for line in self.lines))  # as installed: silent
        with open(self.path(host.SERVICE), "w") as handle:
            handle.write("[Service]\nExecStart=/bin/sh -c 'old form'\n")  # an older version's unit
        with open(self.path(host.RECEIPT)) as handle:
            data = json.load(handle)
        data["items"]["unit:" + host.SERVICE] = self.host.fingerprint("unit:" + host.SERVICE)
        with open(self.path(host.RECEIPT), "w") as handle:
            json.dump(data, handle)
        self.lines.clear()
        self.host.status()
        self.assertTrue(any(line.startswith("ok") and host.SERVICE in line for line in self.lines))  # receipt agrees
        self.assertTrue(any("template" in line and host.SERVICE in line for line in self.lines))
        self.assertFalse(any("template" in line and host.TIMER in line for line in self.lines))


if __name__ == "__main__":
    unittest.main()
