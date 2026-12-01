"""Tests for creating the parent directories of declared `edit` paths before Claude starts (#576)."""
import getpass
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
from kagari_mvi_testkit import TEST_BODY, FakeRunner, edited, issue, labeled  # noqa: E402


class LocalRunner(FakeRunner):
    """Runs the `sudo -u <agent> -- sh -c <script>` directory step for real, as the current user."""

    def __init__(self, routes, fail_mkdir=False):
        super().__init__(routes)
        self.fail_mkdir = fail_mkdir
        self.sudo_calls = []

    def __call__(self, args, cwd=None, input=None, timeout=None):
        if args[:1] == ["sudo"] and "-c" in args and "mkdir" in " ".join(args):
            self.calls.append((list(args), cwd, input))
            self.sudo_calls.append(list(args))
            if self.fail_mkdir:
                raise mvi.CommandError(args, 1, "mkdir: Permission denied")
            done = subprocess.run(args[args.index("--") + 1:], capture_output=True, text=True)
            if done.returncode:
                raise mvi.CommandError(args, done.returncode, done.stdout + done.stderr)
            return done.stdout
        return super().__call__(args, cwd, input, timeout)


class EditDirTest(unittest.TestCase):
    def setUp(self):
        self.name = "kagari-editdir-%d-%s" % (os.getpid(), self.id().rsplit("_", 1)[-1][:8])
        self.root = "/tmp/" + self.name
        self.addCleanup(shutil.rmtree, self.root, True)
        shutil.rmtree(self.root, True)

    def run_worker(self, text, runner_class=LocalRunner, **kwargs):
        found = issue(7, [mvi.APPROVED])
        found["body"] = text
        routes = {("GET", "repos/o/r/issues?"): [found], ("GET", "repos/o/r/issues/7/timeline"): [labeled("upiscium")],
                  ("GET", "repos/o/r/pulls?"): [], ("GET", "repos/o/r/labels"): [],
                  ("POST", "repos/o/r/pulls"): {"number": 70, "html_url": "https://x/pull/70"},
                  ("GET", "repos/o/r"): {"default_branch": "main"}, ("POST", "graphql"): edited(None)}
        runner = runner_class(routes, **kwargs)
        with tempfile.TemporaryDirectory() as tmp:
            worker = mvi.Worker("o/r", run=runner, log=lambda _: None, ledger_path=os.path.join(tmp, "l.json"))
            worker.agent_user = getpass.getuser()
            code = worker.run_once(["upiscium"], tmp)
        return runner, code

    def body(self, *edits):
        return TEST_BODY % 7 + "\n### 追加で許可する操作\n" + "\n".join("- edit: " + e for e in edits) + "\n"

    def claude(self, runner):
        return [a for a, _, _ in runner.calls if "stream-json" in " ".join(a)]

    def comments(self, runner):
        return [b["body"] for b in runner.api_calls("POST", "repos/o/r/issues/7/comments")]

    def test_missing_levels_are_created_0700_by_the_agent_and_passed_to_add_dir(self):  # AC1
        target = self.root + "/a/b"
        runner, _ = self.run_worker(self.body(target + "/marker.txt"))
        self.assertEqual(len(runner.sudo_calls), 1)
        self.assertEqual(runner.sudo_calls[0][:6], ["sudo", "-n", "-u", getpass.getuser(), "-H", "--"])
        for path in (self.root, self.root + "/a", target):
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700, path)
        argv = self.claude(runner)[0]
        self.assertEqual(argv[argv.index("--add-dir") + 1], target)
        # The directory exists before Claude starts.
        self.assertLess(runner.calls.index(next(c for c in runner.calls if c[0] == runner.sudo_calls[0])),
                        runner.calls.index(next(c for c in runner.calls if "stream-json" in " ".join(c[0]))))

    def test_existing_directory_is_kept_and_passed_as_it_is(self):  # AC2
        os.makedirs(self.root + "/a", mode=0o755)
        os.chmod(self.root, 0o755)
        marker = self.root + "/a/keep.txt"
        open(marker, "w").close()
        runner, _ = self.run_worker(self.body(self.root + "/a/marker.txt"))
        self.assertEqual(stat.S_IMODE(os.stat(self.root + "/a").st_mode), 0o755)  # not recreated or chmod-ed
        self.assertTrue(os.path.exists(marker))
        argv = self.claude(runner)[0]
        self.assertEqual(argv[argv.index("--add-dir") + 1], self.root + "/a")

    def test_link_non_directory_or_foreign_owner_blocks_before_claude(self):  # AC3
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        cases = {}
        os.makedirs(self.root)
        os.symlink(other, self.root + "/link")
        cases["symbolic link"] = self.root + "/link/x/marker.txt"
        open(self.root + "/file", "w").close()
        cases["not a directory"] = self.root + "/file/x/marker.txt"
        os.symlink("/nonexistent-576", self.root + "/dangling")
        cases["dangling link"] = self.root + "/dangling/marker.txt"
        for why, path in cases.items():
            with self.subTest(why=why):
                runner, _ = self.run_worker(self.body(path))
                self.assertEqual(self.claude(runner), [])
                self.assertEqual(runner.added_labels()[-1], mvi.BLOCKED)
                comment = self.comments(runner)[-1]
                self.assertIn("blocked [HUMAN_DECISION]", comment)
                self.assertIn("Next:", comment)
                self.assertEqual(os.listdir(other), [])  # nothing was created through the link
        runner, _ = self.run_worker(self.body(self.root + "/x/marker.txt"), runner_class=OtherOwnerRunner)
        self.assertEqual(self.claude(runner), [])
        self.assertIn("blocked [HUMAN_DECISION]", self.comments(runner)[-1])
        self.assertIn("not owned by", self.comments(runner)[-1])

    def test_no_edit_declaration_and_review_create_nothing(self):  # AC4
        for text in (TEST_BODY % 7, TEST_BODY % 7 + "\n### 追加で許可する操作\n- bash: ls -l\n"):
            runner, _ = self.run_worker(text)
            self.assertEqual(runner.sudo_calls, [])
            self.assertEqual(len(self.claude(runner)), 1)
        runner = LocalRunner({})
        worker = mvi.Worker("o/r", run=runner, log=lambda _: None)
        with tempfile.TemporaryDirectory() as tmp:
            worker.run_review(tmp, tmp, 7, ["x"], "diff", "ok", None)
        self.assertEqual(runner.sudo_calls, [])
        self.assertFalse(os.path.exists(self.root))

    def test_creation_failure_blocks_as_operational_without_claude(self):  # AC5
        runner, _ = self.run_worker(self.body(self.root + "/a/marker.txt"), fail_mkdir=True)
        self.assertEqual(self.claude(runner), [])
        comment = self.comments(runner)[-1]
        self.assertIn("blocked [OPERATIONAL]", comment)
        self.assertIn("Next:", comment)
        self.assertEqual(runner.added_labels()[-1], mvi.BLOCKED)


class OtherOwnerRunner(LocalRunner):
    """Same as LocalRunner, but the agent user named to the script is somebody else."""

    def __call__(self, args, cwd=None, input=None, timeout=None):
        if args[:1] == ["sudo"] and "-c" in args:
            args = list(args[:-1]) + ["nobody-576"]
        return super().__call__(args, cwd, input, timeout)


if __name__ == "__main__":
    unittest.main()
