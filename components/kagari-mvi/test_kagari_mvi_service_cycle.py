"""#612: the generated service runs orientation-once after update-once and before cleanup-once, never fails
because of it, and logs the GitHub calls of the run (`github core used: A -> B (+N)`)."""
import os
import shutil
import subprocess
import tempfile
import unittest

import kagari_mvi_host as host
import kagari_mvi_orientation as orientation
import kagari_mvi_service as service

CMD = "/usr/bin/python3 %s/components/kagari-mvi/kagari_mvi.py" % host.CHECKOUT
COUNTING_GH = ('#!/bin/sh\n[ "$*" = "api rate_limit --jq .resources.core.used" ] || exit 9\n'
               'n=$(cat "$0.n" 2>/dev/null || echo 0); echo $((n+1)) > "$0.n"\n'
               '[ "$n" = 0 ] && echo 120 || echo 157\n')  # 120 before the run, 157 after


def fake_gh(tmp, script):
    """A directory holding a `gh` that runs `script`, to put first in PATH."""
    os.makedirs(os.path.join(tmp, "bin"), exist_ok=True)
    path = os.path.join(tmp, "bin", "gh")
    with open(path, "w") as handle:
        handle.write(script)
    os.chmod(path, 0o755)
    return os.path.dirname(path)


def run_body(tmp, listing, codes=None, gh=COUNTING_GH):
    """Run the generated ExecStart body with the real `sh`, a fake KAGARI command and a fake `gh`.
    `codes` maps "<entry> <repo>" or "<entry>" to an exit code. Returns (code, calls, stdout, stderr)."""
    body = host.unit_texts()[host.SERVICE].split("ExecStart=/bin/sh -c '", 1)[1].rsplit("'\n", 1)[0]
    body = body.replace("$$", "$")
    log, fake, path = (os.path.join(tmp, name) for name in ("calls.log", "fake.sh", "targets"))
    for name in (log, os.path.join(tmp, "bin", "gh.n")):
        if os.path.exists(name):
            os.remove(name)
    cases = "\n".join('"%s"|"%s "*) exit %d;;' % (key, key, code) if " " not in key else '"%s") exit %d;;' % (key, code)
                      for key, code in (codes or {}).items())
    with open(fake, "w") as handle:
        handle.write('#!/bin/sh\ncat > /dev/null\necho "$*" >> %s\ncase "$1 $3" in\n%s\n*) exit 0;;\nesac\n'
                     % (log, cases))
    os.chmod(fake, 0o755)
    with open(path, "w") as handle:
        handle.write(listing)
    env = dict(os.environ, PATH=fake_gh(tmp, gh) + os.pathsep + os.environ.get("PATH", ""))
    done = subprocess.run(["sh", "-c", body.replace(CMD, fake).replace(host.TARGETS, path)],
                          capture_output=True, text=True, env=env)
    calls = []
    if os.path.exists(log):
        with open(log) as handle:
            calls = handle.read().splitlines()
    return done.returncode, calls, done.stdout, done.stderr


class OrientationInTheCycleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def kinds(self, calls):
        return [(c.split()[0], c.split()[2]) for c in calls]

    def test_orientation_once_runs_for_every_repo_after_update_once_and_before_cleanup_once(self):  # AC1
        code, calls, _, err = run_body(self.tmp, "a/x alice\nb/y bob\n")
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(self.kinds(calls[:2])), [("work-once", "a/x"), ("work-once", "b/y")])
        self.assertEqual(self.kinds(calls[2:]), [("update-once", "a/x"), ("update-once", "b/y"),
                                                 ("merge-once", "a/x"), ("merge-once", "b/y"),
                                                 ("orientation-once", "a/x"), ("orientation-once", "b/y"),
                                                 ("cleanup-once", "a/x"), ("cleanup-once", "b/y")])
        self.assertIn("orientation-once --repo a/x --out-dir %s" % orientation.DEFAULT_DIR, calls)
        self.assertEqual(service.ORIENTATION_DIR, orientation.DEFAULT_DIR)

    def test_an_orientation_failure_is_logged_with_the_repo_and_fails_nothing(self):  # AC2
        code, calls, _, err = run_body(self.tmp, "a/x alice\nb/y bob\n", {"orientation-once a/x": 1})
        self.assertEqual(code, 0, err)
        self.assertEqual(len(calls), 10)  # the other orientation-once and both cleanup-once still ran
        self.assertEqual(self.kinds(calls[-3:]), [("orientation-once", "b/y"), ("cleanup-once", "a/x"),
                                                  ("cleanup-once", "b/y")])
        self.assertIn("orientation-once failed (exit 1, service not failed): a/x", err)
        self.assertNotIn(": b/y", err)
        code, calls, _, err = run_body(self.tmp, "a/x alice\nb/y bob\n", {"orientation-once": 1})
        self.assertEqual((code, len(calls)), (0, 10), err)

    def test_merge_once_runs_after_update_once_and_before_orientation_once(self):  # #697 AC7
        code, calls, _, err = run_body(self.tmp, "a/x alice\nb/y bob\n")
        self.assertEqual(code, 0, err)
        order = [c.split()[0] for c in calls[2:]]
        self.assertEqual(order, ["update-once"] * 2 + ["merge-once"] * 2 + ["orientation-once"] * 2 + ["cleanup-once"] * 2)
        self.assertIn("merge-once --repo a/x --workdir /srv/kagari", calls)
        self.assertIn("merge-once --repo b/y --workdir /srv/kagari", calls)

    def test_a_merge_once_failure_is_logged_and_stops_nothing(self):  # #697 AC7
        passing = run_body(self.tmp, "a/x alice\nb/y bob\n")[1]
        code, calls, _, err = run_body(self.tmp, "a/x alice\nb/y bob\n", {"merge-once a/x": 1})
        self.assertEqual(code, 0, err)
        self.assertEqual(self.kinds(calls[2:]), self.kinds(passing[2:]))  # everything after it still ran
        self.assertEqual(self.kinds(calls[-5:]), [("merge-once", "b/y"), ("orientation-once", "a/x"),
                                                  ("orientation-once", "b/y"), ("cleanup-once", "a/x"), ("cleanup-once", "b/y")])
        self.assertIn("merge-once failed (exit 1, service not failed): a/x", err)
        self.assertNotIn("merge-once failed", run_body(self.tmp, "a/x alice\n")[3])  # without the failure: no such line
        code, calls, _, err = run_body(self.tmp, "a/x alice\n", {"merge-once": 3})  # usage limit: not logged as a failure
        self.assertEqual((code, len(calls)), (0, 5), err)
        self.assertNotIn("merge-once failed", err)
        code, _, _, _ = run_body(self.tmp, "a/x alice\n", {"merge-once": 1, "cleanup-once": 1})
        self.assertEqual(code, 1)  # a merge-once failure does not hide another failure

    def test_work_update_and_cleanup_failures_still_fail_the_service(self):  # AC3
        for entry in ("work-once", "update-once", "cleanup-once"):
            code, calls, _, err = run_body(self.tmp, "a/x alice\nb/y bob\n", {entry + " a/x": 1})
            self.assertEqual((code, len(calls)), (1, 10), (entry, err))
            self.assertEqual(sum(c.startswith("orientation-once") for c in calls), 2, entry)
        code, _, _, _ = run_body(self.tmp, "a/x alice\n", {"orientation-once": 1, "cleanup-once": 1})
        self.assertEqual(code, 1)  # an orientation failure does not hide another failure


class GithubCallsMeasuredTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def test_the_difference_of_core_used_is_logged_on_one_line(self):  # AC4
        code, calls, out, err = run_body(self.tmp, "a/x alice\n")
        self.assertEqual(code, 0, err)
        self.assertIn("github core used: 120 -> 157 (+37)\n", out)
        self.assertEqual(out.count("github core used"), 1)
        with open(os.path.join(self.tmp, "bin", "gh.n")) as handle:
            self.assertEqual(handle.read().strip(), "2")  # read once before and once after the run

    def test_an_unreadable_count_logs_the_reason_and_the_run_goes_on(self):  # AC4
        failing = '#!/bin/sh\necho "error connecting to api.github.com" >&2\necho "check your network *" >&2\nexit 1\n'
        for script, reason in ((failing, "unreadable (gh exit 1): error connecting to api.github.com check your network *"),
                               ("#!/bin/sh\necho null\n", "unreadable (not a number): null")):
            code, calls, out, err = run_body(self.tmp, "a/x alice\n", gh=script)
            self.assertEqual((code, len(calls)), (0, 5), err)
            self.assertIn("kagari-mvi: github core used " + reason, err)
            self.assertIn("github core used: not measured", err)
            self.assertNotIn("->", out + err)
        code, calls, _, err = run_body(self.tmp, "a/x alice\n", {"cleanup-once": 1}, gh=failing)
        self.assertEqual((code, len(calls)), (1, 5), err)  # the measurement does not change the result

    def test_no_gh_on_path_is_a_reason_too(self):  # AC4
        body = service.USED + 'echo "u0=[$$u0]"'
        env = {"PATH": self.tmp}  # no gh, and no other command needed
        done = subprocess.run([shutil.which("sh"), "-c", body.replace("$$", "$")], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0)
        self.assertIn("u0=[]", done.stdout)
        self.assertIn("github core used unreadable (gh exit 127)", done.stderr)


class UnitTextTest(unittest.TestCase):
    def test_the_timer_interval_is_unchanged(self):  # AC6
        timer = host.unit_texts()[host.TIMER]
        self.assertEqual(timer, "[Unit]\nDescription=KAGARI MVI timer\n\n[Timer]\nOnBootSec=5min\n"
                                "OnUnitInactiveSec=10min\n\n[Install]\nWantedBy=timers.target\n")

    def test_the_service_body_has_no_percent_or_quote_and_every_dollar_doubled(self):  # AC5 (systemd quoting)
        body = service.loop(CMD, host.TARGETS)
        self.assertNotIn("%", body)
        self.assertNotIn("'", body)
        self.assertNotIn("$", body.replace("$$", ""))


if __name__ == "__main__":
    unittest.main()
