"""#436 3c: WORKERS in a target row; the service starts them all at once, waits, then cleans up."""
import os
import shutil
import subprocess
import tempfile
import unittest

import kagari_mvi as mvi
import kagari_mvi_consts as consts
import kagari_mvi_host as host
import kagari_mvi_service as service
import kagari_mvi_targets as targets
from kagari_mvi_exec import CommandError
from test_kagari_mvi_service_cycle import fake_gh

CMD = "/usr/bin/python3 %s/components/kagari-mvi/kagari_mvi.py" % host.CHECKOUT


class WorkersParseTest(unittest.TestCase):
    def test_three_rows_give_1_2_and_0_workers(self):
        rows = ["a/x alice", "b/y bob 2", "c/z carol %d" % (consts.MAX_WORKERS + 1)]
        self.assertEqual([service.workers_of(targets.entry(r)) for r in rows], [1, 2, 0])

    def test_the_bounds_and_odd_values(self):
        for value, want in (("1", 1), (str(consts.MAX_WORKERS), consts.MAX_WORKERS), ("0", 0),
                            (str(consts.MAX_WORKERS + 1), 0), (str(consts.MAX_WORKERS * 10), 0), ("-1", 0), ("x", 0), ("01", 0), ("2.0", 0)):
            self.assertEqual(service.workers_of(["o/r", "a", value]), want, value)
        self.assertEqual(service.workers_of(["o/r", "a", "2", "extra"]), 0)
        self.assertEqual(service.workers_of(["o/r"]), 1)


class ServiceRunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.log = os.path.join(self.root, "calls.log")

    def run_service(self, listing, codes=None, expect_overlap=0):
        """Run the generated ExecStart body with `sh`. Every work-once logs `start`, then waits until
        `expect_overlap` work-once have started (so they must be running at once), then logs `end`."""
        body = host.unit_texts()[host.SERVICE].split("ExecStart=/bin/sh -c '", 1)[1].rsplit("'\n", 1)[0].replace("$$", "$")
        fake, path = os.path.join(self.root, "fake.sh"), os.path.join(self.root, "targets")
        if os.path.exists(self.log):
            os.remove(self.log)
        cases = "\n".join('"%s") exit %d;;' % item for item in (codes or {}).items())
        with open(fake, "w") as handle:
            handle.write('#!/bin/sh\ncat > /dev/null\nL=%s\n'
                         'if [ "$1" = work-once ]; then echo "start $*" >> $L; i=0\n'
                         '  while [ $(grep -c ^start $L) -lt %d ] && [ $i -lt 100 ]; do sleep 0.05; i=$((i+1)); done\n'
                         '  echo "end $*" >> $L; else echo "$*" >> $L; fi\n'
                         'case "$1 $3" in\n%s\n*) exit 0;;\nesac\n' % (self.log, expect_overlap, cases))
        os.chmod(fake, 0o755)
        with open(path, "w") as handle:
            handle.write(listing)
        body = body.replace(CMD, fake).replace(host.TARGETS, path)
        env = dict(os.environ, PATH=fake_gh(self.root, "#!/bin/sh\necho 1\n") + os.pathsep + os.environ.get("PATH", ""))
        result = subprocess.run(["sh", "-c", body], capture_output=True, text=True, env=env)
        calls = open(self.log).read().splitlines() if os.path.exists(self.log) else []
        return result.returncode, calls, result.stderr

    def test_all_workers_run_at_once_and_cleanup_follows_all_of_them(self):
        code, calls, _ = self.run_service("a/x alice\nb/y bob 2\n", expect_overlap=3)
        self.assertEqual(code, 0)
        self.assertEqual([c.split()[0] for c in calls], ["start"] * 3 + ["end"] * 3 + ["update-once"] * 2
                         + ["merge-once"] * 2 + ["orientation-once"] * 2 + ["cleanup-once"] * 2)
        self.assertEqual(sum(c.startswith("start work-once --repo b/y") for c in calls), 2)
        self.assertEqual([c.split()[2] for c in calls[6:]], ["a/x", "b/y"] * 4)  # update, merge, orientation, cleanup

    def test_one_failing_worker_does_not_stop_the_others_and_fails_the_service(self):
        code, calls, err = self.run_service("a/x alice\nb/y bob 2\n", {"work-once a/x": 1})
        self.assertEqual(code, 1)
        self.assertEqual(sum(c.startswith("end ") for c in calls), 3)
        self.assertEqual(sum(c.startswith("cleanup-once") for c in calls), 2)
        self.assertEqual(sum(c.startswith("update-once") for c in calls), 2)
        self.assertIn("work-once failed (exit 1): a/x", err)

    def test_usage_limit_exit_3_is_a_success(self):
        code, calls, _ = self.run_service("a/x alice\nb/y bob 2\n", {"work-once b/y": consts.USAGE_LIMIT_EXIT, "cleanup-once a/x": consts.USAGE_LIMIT_EXIT})
        self.assertEqual((code, len(calls)), (0, 14))

    def test_an_invalid_row_is_logged_not_run_and_the_others_run(self):
        code, calls, err = self.run_service("a/x alice %d\nb/y bob\nc/z c 2 extra\n" % (consts.MAX_WORKERS + 1))
        self.assertIn("invalid WORKERS, row not run: a/x alice %d" % (consts.MAX_WORKERS + 1), err)
        self.assertIn("row not run: c/z c 2 extra", err)
        self.assertEqual([c.split()[:3] for c in calls if not c.startswith("end")],
                         [["start", "work-once", "--repo"], ["update-once", "--repo", "b/y"], ["merge-once", "--repo", "b/y"],
                          ["orientation-once", "--repo", "b/y"], ["cleanup-once", "--repo", "b/y"]])
        self.assertEqual(code, 1)

    def test_an_empty_or_missing_list_calls_nothing(self):
        code, calls, _ = self.run_service("")
        self.assertEqual((code, calls), (0, []))
        self.assertEqual(host.unit_texts()[host.SERVICE].count("ConditionPathExists=" + host.TARGETS), 1)

    def test_the_service_passes_systemd_analyze_verify(self):
        exe = shutil.which("systemd-analyze")
        if not exe:
            self.skipTest("systemd-analyze is not available here")
        path = os.path.join(self.root, "kagari-mvi.service")
        with open(path, "w") as handle:
            handle.write(host.unit_texts()[host.SERVICE])
        done = subprocess.run([exe, "verify", path], capture_output=True, text=True)
        problems = [l for l in done.stderr.splitlines() if "kagari-mvi.service" in l and "User=" not in l
                    and "/opt/kagari" not in l and "Executable" not in l and "/bin/sh" not in l]
        self.assertEqual(problems, [], done.stderr)


class RegisterWorkersTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.listing = os.path.join(self.root, host.TARGETS.lstrip("/"))

    def gh(self, args, **kw):
        if "contents/" in args[-1]:
            raise CommandError(args, 1, "gh: Not Found (HTTP 404)")
        return "[]" if args[-1].endswith("labels") else "{}"

    def register(self, repo, actors=None, workers=None):
        return targets.register(repo, actors, root=self.root, run=self.gh, out=lambda s: None, workers=workers)

    def test_register_workers_unregister_and_the_old_two_field_row(self):
        os.makedirs(os.path.dirname(self.listing))
        with open(self.listing, "w") as handle:
            handle.write("# note\nold/r alice\n")
        self.register("o/r", ["bob"], workers=2)
        with open(self.listing) as handle:
            self.assertEqual(handle.read(), "# note\nold/r alice\no/r bob 2\n")
        self.assertEqual(targets.read_workers(self.listing), {"old/r": 1, "o/r": 2})
        self.assertEqual(targets.read_targets(self.listing), {"old/r": "alice", "o/r": "bob"})
        self.register("o/r", ["bob"], workers=2)  # again: nothing changes
        with self.assertRaises(ValueError):
            self.register("o/r", ["bob"], workers=3)
        targets.unregister("o/r", root=self.root, out=lambda s: None)
        with open(self.listing) as handle:
            self.assertEqual(handle.read(), "# note\nold/r alice\n")

    def test_workers_out_of_range_is_refused_before_anything_is_written(self):
        for value in (0, consts.MAX_WORKERS + 1, -1):
            with self.assertRaises(ValueError):
                self.register("o/r", workers=value)
        self.assertFalse(os.path.exists(self.listing))

    def test_the_cli_parses_workers(self):
        self.assertEqual(mvi.parse_args(["register", "o/r", "--workers", "2"]).workers, 2)
        self.assertIsNone(mvi.parse_args(["register", "o/r"]).workers)

    def test_status_shows_the_workers_of_every_row(self):
        os.makedirs(os.path.dirname(self.listing))
        with open(self.listing, "w") as handle:
            handle.write("a/x alice\nb/y bob 2\nc/z c %d\n" % (consts.MAX_WORKERS + 1))
        lines = []
        host.Host(root=self.root, out=lines.append).status()
        self.assertIn("target     a/x (actor alice, workers 1)", lines)
        self.assertIn("target     b/y (actor bob, workers 2)", lines)
        self.assertIn("target     c/z (actor c, workers invalid: row not run)", lines)


if __name__ == "__main__":
    unittest.main()
