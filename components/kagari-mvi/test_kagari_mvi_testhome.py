"""Tests for the throwaway HOME of the runner's test run: TEST_SCRIPT deletes it afterwards (#626)."""
import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi_consts as consts  # noqa: E402
import kagari_mvi_exec as ex  # noqa: E402
from test_kagari_mvi_mark import LocalKiller, alive  # noqa: E402

# The script before #626 (with `exec`, no deletion): the reference for "the same as before".
OLD_SCRIPT = ('cd "$1" && umask 002 && HOME=$(mktemp -d) && export HOME && '
              'exec timeout -k %d "$3" sh -c "$2" 2>&1' % consts.KILL_GRACE_SECONDS)
GRACE = "-k %d " % consts.KILL_GRACE_SECONDS


def short_grace(script):
    """The same script with a 1 s KILL grace, so that the TERM -> KILL path runs fast."""
    assert GRACE in script
    return script.replace(GRACE, "-k 1 ")


class Run:
    """Runs a test script as `as_agent` does (sh -c SCRIPT sh cwd command seconds), with mktemp in a private dir."""

    def __init__(self, test):
        self.tmp = tempfile.mkdtemp()  # TMPDIR: every `mktemp -d` of the script lands here
        self.cwd = tempfile.mkdtemp()
        test.addCleanup(subprocess.run, ["rm", "-rf", self.tmp, self.cwd])
        test.addCleanup(subprocess.run, ["chmod", "-R", "u+rwx", self.tmp])

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if k != "KAGARI_RUN"}
        env.update(TMPDIR=self.tmp, **extra)
        return env

    def __call__(self, script, command, seconds="20"):
        proc = subprocess.run(["sh", "-c", script, "sh", self.cwd, command, seconds], env=self.env(),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        return proc.returncode, proc.stdout, proc.stderr

    def homes(self):
        return sorted(os.listdir(self.tmp))


class HomeRemovedTest(unittest.TestCase):
    def setUp(self):
        self.run_script = Run(self)

    def test_a_passing_test_leaves_no_home_and_it_really_had_one(self):
        code, out, _ = self.run_script(ex.TEST_SCRIPT, 'echo "home=$HOME"; test -d "$HOME" && pwd')
        self.assertEqual(code, 0)
        self.assertIn("home=%s/tmp." % self.run_script.tmp, out)  # HOME was the mktemp -d result
        self.assertIn(self.run_script.cwd, out)  # and the test ran in $1
        self.assertEqual(self.run_script.homes(), [])

    def test_a_failing_test_leaves_no_home_and_keeps_its_code(self):
        for wanted in (1, 2, 42, 125, 127):
            code, _, _ = self.run_script(ex.TEST_SCRIPT, "exit %d" % wanted)
            self.assertEqual(code, wanted)
            self.assertEqual(self.run_script.homes(), [], wanted)

    def test_a_timed_out_test_leaves_no_home_and_keeps_124(self):
        code, _, _ = self.run_script(ex.TEST_SCRIPT, "sleep 30", "1")
        self.assertEqual(code, 124)
        self.assertEqual(self.run_script.homes(), [])

    def test_a_test_that_ignores_term_is_killed_and_leaves_no_home(self):
        code, _, _ = self.run_script(short_grace(ex.TEST_SCRIPT), "trap '' TERM; sleep 30", "1")
        self.assertEqual(code, -9)  # timeout -k: TERM, then KILL; timeout re-raises it, and so does the script
        self.assertEqual(self.run_script.homes(), [])

    def test_files_the_test_wrote_go_with_the_home_even_unwritable_ones(self):
        write = ('mkdir -p "$HOME/.cache/x" && echo c > "$HOME/.cache/x/f" && echo p > "$HOME/.profile" && '
                 'chmod 0 "$HOME/.cache/x" && chmod 500 "$HOME/.cache" && ls -A "$HOME"')
        code, out, _ = self.run_script(ex.TEST_SCRIPT, write)
        self.assertEqual(code, 0)
        self.assertIn(".cache", out)  # the files existed during the test
        self.assertEqual(self.run_script.homes(), [])

    def test_only_this_runs_home_is_deleted(self):
        bystander = os.path.join(self.run_script.tmp, "tmp.other")
        os.mkdir(bystander)
        with open(os.path.join(self.run_script.cwd, "keep"), "w") as handle:
            handle.write("k")
        code, _, _ = self.run_script(ex.TEST_SCRIPT, 'touch "$HOME/x"')
        self.assertEqual(code, 0)
        self.assertEqual(self.run_script.homes(), ["tmp.other"])
        self.assertTrue(os.path.exists(os.path.join(self.run_script.cwd, "keep")))

    def test_the_old_script_did_leave_its_home(self):
        """Control: the check above does notice a left-over HOME."""
        self.run_script(OLD_SCRIPT, "true")
        self.assertEqual(len(self.run_script.homes()), 1)


def same_exit_code(new, old):
    """128+n (n in 1..15) and -n are the same: a timeout that re-sends KILL to itself differs by OS."""
    def norm(code):
        return -(code - 128) if 129 <= code <= 143 else code
    return norm(new) == norm(old)


class SameExitCodeTest(unittest.TestCase):
    def test_signal_exit_codes_equal_negative_signals_only_in_range(self):
        for new, old in ((-9, 137), (137, -9), (-15, 143), (-1, 129), (7, 7), (-9, -9)):
            self.assertTrue(same_exit_code(new, old), (new, old))
        for new, old in ((3, -3), (124, -4), (-9, 136), (-9, 144), (-16, 144), (128, 0), (0, 1), (-9, -15)):
            self.assertFalse(same_exit_code(new, old), (new, old))


class SameAsBeforeTest(unittest.TestCase):
    """Exit code, merged output and the timeout match the script before #626."""

    CASES = [("true", "20"), ("echo out; echo err >&2; echo out2", "20"), ("echo a; exit 3", "20"),
             ("printf 'no newline'", "20"), ("echo e >&2; exit 1", "20"), ("nosuchcommand_626", "20"),
             ("echo before; sleep 30", "1"), ("trap '' TERM; echo stubborn; sleep 30", "1"),
             ("echo s; kill -TERM $$", "20"), ("echo s; kill -KILL $$", "20"), ("kill -SEGV $$", "20"),
             ("kill -HUP $$", "20"), ("echo $HOME | grep -q tmp. && echo home-ok", "20")]

    def test_code_and_output_are_unchanged(self):
        run_script = Run(self)
        for command, seconds in self.CASES:
            with self.subTest(command=command):
                old = run_script(short_grace(OLD_SCRIPT), command, seconds)
                new = run_script(short_grace(ex.TEST_SCRIPT), command, seconds)
                self.assertTrue(same_exit_code(new[0], old[0]), (new[0], old[0]))
                self.assertEqual(new[1], old[1])
                self.assertEqual(new[2], old[2])

    def test_stderr_is_merged_into_stdout_in_order(self):
        code, out, err = Run(self)(ex.TEST_SCRIPT, "echo 1; echo 2 >&2; echo 3")
        self.assertEqual((code, out, err), (0, "1\n2\n3\n", ""))

    def test_the_runner_still_passes_the_script_with_the_configured_grace(self):
        self.assertIn("timeout " + GRACE + '"$3"', ex.TEST_SCRIPT)
        self.assertNotRegex(ex.TEST_SCRIPT, r"^cd[^\n]*exec")
        worker = LocalKiller()
        worker.agent_config_dir = ""
        argv = worker.as_agent("/w", ["t", "9"], "m", login=False)
        self.assertEqual(argv[argv.index("-c") + 1:], [ex.TEST_SCRIPT, "sh", "/w", "t", "9"])


class ReadmeTest(unittest.TestCase):
    def test_readme_says_the_home_is_deleted_after_the_test(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "README.md"), encoding="utf-8") as f:
            text = f.read()
        step = text.split("7. **テストを実行し直す**", 1)[1].split("\n8. ", 1)[0]
        for word in ("mktemp -d", "中身ごと削除", "その実行が作った HOME だけ", "timeout -k", "KAGARI_RUN", "#626"):
            self.assertIn(word, step)


class MarkStillStopsTheTestTest(unittest.TestCase):
    """#584: the shell that now waits keeps KAGARI_RUN, so a kill by the mark stops the shell and the test."""

    def test_kill_by_mark_stops_every_process_of_the_test(self):
        run_script = Run(self)
        pidfile = os.path.join(run_script.cwd, "pid")
        proc = subprocess.Popen(["sh", "-c", ex.TEST_SCRIPT, "sh", run_script.cwd,
                                 'echo $$ > pid; sleep 60', "60"], env=run_script.env(KAGARI_RUN="o__r:7:test:aaaa"),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        text = ""
        for _ in range(100):
            if os.path.exists(pidfile):
                with open(pidfile) as handle:
                    text = handle.read().strip()
                if text:
                    break
            time.sleep(0.05)
        test_pid = int(text)
        self.assertTrue(alive(proc.pid) and alive(test_pid))
        LocalKiller().kill_agent_processes(mark="o__r:7:test:aaaa")
        proc.wait(timeout=10)
        self.assertNotEqual(proc.returncode, 0)
        for _ in range(50):
            if not alive(test_pid):
                break
            time.sleep(0.1)
        self.assertFalse(alive(test_pid))


if __name__ == "__main__":
    unittest.main()
