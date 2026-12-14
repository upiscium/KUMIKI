"""Tests for Pi as the executor of an Issue (#433): the extension's decision, pinned version, argv, outcome."""
import json
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_issue as issue_mod  # noqa: E402
import kagari_mvi_ledger as ledger  # noqa: E402
import kagari_mvi_pi as pi  # noqa: E402
import kagari_mvi_pi_hook as phook  # noqa: E402
from kagari_mvi_testkit import TEST_BODY, issue, labeled, edited, FakeRunner  # noqa: E402

PI_BODY = TEST_BODY + "\n### 実行役：pi\n"
EVENTS = "\n".join(json.dumps(e) for e in (
    {"type": "agent_start"},
    {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "done\nstatus: COMPLETED"}]}},
    {"type": "agent_settled"}))


class HookDecisionTest(unittest.TestCase):  # AC1: the extension's decision, as a Python table
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = os.path.join(self.tmp.name, "wt")
        os.makedirs(self.work)
        self.grants, self.audit = self.work + ".grants.json", self.work + ".audit.jsonl"

    def ask(self, tool, tool_input, protected=(), grants=()):
        with open(self.grants, "w") as handle:
            json.dump({"grants": list(grants), "protected": [os.path.join(self.work, p) for p in protected]}, handle)
        out, code = phook.hook(self.grants, self.audit, self.work, json.dumps({"toolName": tool, "input": tool_input}))
        return code, (json.loads(out) if out else None)

    def blocked(self, tool, tool_input, **kwargs):
        code, answer = self.ask(tool, tool_input, **kwargs)
        self.assertEqual(code, 0)
        return answer["block"]

    def test_write_outside_the_worktree_is_blocked(self):
        for path in ("/etc/passwd", "../x.txt", "sub/../../x.txt", "~/x", self.tmp.name + "/other"):
            self.assertTrue(self.blocked("write", {"path": path, "content": "x"}), path)
        self.assertFalse(self.blocked("write", {"path": "a/b.txt", "content": "x"}))
        self.assertFalse(self.blocked("edit", {"path": os.path.join(self.work, "a.py")}))

    def test_a_link_out_of_the_worktree_is_blocked(self):
        os.symlink(self.tmp.name, os.path.join(self.work, "out"))
        self.assertTrue(self.blocked("write", {"path": "out/x.txt"}))

    def test_denied_commands_are_blocked(self):
        for command in ("curl http://x", "git push origin main", "FOO=1 gh pr list", "bash -c 'sudo ls'"):
            self.assertTrue(self.blocked("bash", {"command": command}), command)
        self.assertFalse(self.blocked("bash", {"command": "ls -la"}))
        self.assertFalse(self.blocked("read", {"path": "/etc/hostname"}))

    def test_protected_files_are_blocked_unless_the_issue_declared_them(self):
        for path in ("CLAUDE.md", "sub/AGENTS.md", ".claude/x.json", ".github/workflows/ci.yml"):
            self.assertTrue(self.blocked("edit", {"path": path}), path)
        self.assertFalse(self.blocked("edit", {"path": "CLAUDE.md"}, protected=["CLAUDE.md"]))
        self.assertTrue(self.blocked("edit", {"path": "AGENTS.md"}, protected=["CLAUDE.md"]))

    def test_unknown_tools_and_bad_input_are_blocked(self):
        self.assertTrue(self.blocked("web_fetch", {}))
        self.assertTrue(self.blocked("write", {}))
        for stdin in ("not json", "[]", ""):
            self.assertEqual(phook.hook(self.grants, self.audit, self.work, stdin), ("", 2), stdin)
        os.remove(self.grants)  # no snapshot: fail closed
        self.assertEqual(phook.hook(self.grants, self.audit, self.work, json.dumps({"toolName": "bash", "input": {"command": "ls"}}))[1], 2)

    def test_denials_and_grant_allows_reach_the_audit(self):
        grant = {"id": "g1", "kind": "bash", "match": "make test", "scope": "repo", "repo": "o/r",
                 "expires": "2999-01-01T00:00:00Z"}
        self.ask("bash", {"command": "curl x"})
        self.ask("bash", {"command": "make test"}, grants=[grant])
        records = ledger.read_audit(self.audit)
        self.assertEqual([(r["decision"], r["grant"]) for r in records], [("deny", None), ("allow", "g1")])

    def test_the_extension_blocks_on_anything_but_a_clear_allow(self):
        with open(pi.EXTENSION, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("@CONFIG@", text)
        self.assertIn("answer.block === false", text)
        self.assertIn("catch (error)", text)
        self.assertIn("block: true", text.split("catch (error)")[1])


class OutcomeTest(unittest.TestCase):  # AC4
    LIMITS = (3000, 40)

    def outcome(self, output, failed=False):
        return pi.pi_outcome(output, failed, self.LIMITS)

    def test_a_settled_run_with_a_status_line_completes(self):
        self.assertTrue(self.outcome(EVENTS)["completed"])
        self.assertEqual(self.outcome(EVENTS)["status"], "COMPLETED")

    def test_without_agent_settled_it_is_not_completed(self):
        cut = "\n".join(EVENTS.splitlines()[:-1])
        result = self.outcome(cut)
        self.assertFalse(result["completed"])
        self.assertTrue(result["errored"])

    def test_without_a_status_line_it_is_not_completed(self):
        text = EVENTS.replace("status: COMPLETED", "all done")
        result = self.outcome(text)
        self.assertFalse(result["completed"])
        self.assertEqual(result["status"], "(none)")

    def test_broken_json_is_not_completed(self):
        result = self.outcome(EVENTS + "\n{broken")
        self.assertFalse(result["completed"])
        self.assertTrue(result["broken"])
        self.assertFalse(self.outcome("", False)["completed"])

    def test_a_blocked_status_and_a_failed_command_are_not_completed(self):
        blocked = EVENTS.replace("status: COMPLETED", "status: BLOCKED: TECHNICAL: x")
        self.assertFalse(self.outcome(blocked)["completed"])
        self.assertFalse(self.outcome(EVENTS, failed=True)["completed"])  # exit code 0 or not: the events decide


class ArgvTest(unittest.TestCase):  # AC3
    def test_the_safety_flags_are_always_in_the_argv(self):
        argv = pi.pi_argv("/nix/store/x/bin/pi", "/d/ext.mjs", "/d", "/d/SYSTEM.md", "do it")
        for flag in ("-ne", "-na", "-nc", "--no-mcp", "--offline", "--no-session"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[:5], ["env", "PI_CODING_AGENT_DIR=/d", "/nix/store/x/bin/pi", "--mode", "json"])
        self.assertNotIn("--agent-dir", argv)  # Pi 1.6.0 rejects it (Unknown option)
        self.assertEqual(argv[argv.index("-e") + 1], "/d/ext.mjs")
        self.assertEqual(argv[argv.index("--tools") + 1], "read,bash,edit,write")
        self.assertEqual(argv[argv.index("--model") + 1], "qwen3.8-flash-next-coder")
        self.assertEqual(argv.count("-e"), 1)  # only KAGARI's own extension

    def test_the_constants_and_models_json_use_the_new_model(self):  # AC3
        import kagari_mvi_tsumgi as ts
        self.assertEqual((ts.TSUMGI_MODEL, ts.INPUT_TOKEN_LIMIT, ts.MAX_OUTPUT_TOKENS),
                         ("qwen3.8-flash-next-coder", 131072, 8192))
        model = pi.models_json()["providers"]["tsumgi"]["models"][0]
        self.assertEqual((model["id"], model["contextWindow"], model["maxTokens"]),
                         (ts.TSUMGI_MODEL, 131072, 8192))

    def test_compaction_reserve_is_between_the_output_limit_and_the_window(self):  # AC4
        import kagari_mvi_tsumgi as ts
        compaction = pi.settings_json()["compaction"]
        self.assertGreaterEqual(compaction["reserveTokens"], ts.MAX_OUTPUT_TOKENS)
        self.assertLess(compaction["reserveTokens"], ts.INPUT_TOKEN_LIMIT)
        self.assertLess(compaction["keepRecentTokens"], ts.INPUT_TOKEN_LIMIT - compaction["reserveTokens"])


class DirsTest(unittest.TestCase):  # AC1, AC2
    def test_guard_dir_is_read_only_and_agent_dir_is_writable_and_both_are_removed(self):
        steps = pi.PiSteps()
        with tempfile.TemporaryDirectory() as tmp:
            guard, agent = os.path.join(tmp, "w.pi-guard"), os.path.join(tmp, "w.pi-agent")
            steps.write_guard_dir(guard, "RULES", "/g", "/a", "/w")
            steps.write_agent_dir(agent)
            self.assertEqual(sorted(os.listdir(guard)), ["SYSTEM.md", "kagari-guard.mjs"])
            self.assertEqual(os.stat(guard).st_mode & 0o777, 0o555)
            for name in os.listdir(guard):
                self.assertEqual(os.stat(os.path.join(guard, name)).st_mode & 0o777, 0o444)
            self.assertEqual(sorted(os.listdir(agent)), ["models.json", "settings.json"])
            self.assertEqual(os.stat(agent).st_mode & 0o770, 0o770)
            argv = pi.pi_argv("pi", os.path.join(guard, "kagari-guard.mjs"), agent, os.path.join(guard, "SYSTEM.md"), "p")
            self.assertEqual(argv[1], "PI_CODING_AGENT_DIR=" + agent)
            self.assertEqual(os.path.dirname(argv[argv.index("-e") + 1]), guard)
            self.assertEqual(os.path.dirname(argv[argv.index("--system-prompt") + 1]), guard)
            for path in (guard, agent):
                steps.remove_agent_dir(path)
                self.assertFalse(os.path.lexists(path))

    def test_agent_dir_keeps_the_shared_parents_setgid_so_the_agent_can_read_its_files(self):
        # caspar (2026-12-13): a plain chmod 0o770 dropped setgid, the files got kagari-runner's own group, and Pi
        # (kagari-agent) failed with EACCES on settings.json and "Unknown provider". The parent is setgid, like wt.
        steps = pi.PiSteps()
        with tempfile.TemporaryDirectory() as tmp:
            parent = os.path.join(tmp, "wt")
            os.mkdir(parent)
            os.chmod(parent, 0o2770)
            agent = os.path.join(parent, "w.pi-agent")
            steps.write_agent_dir(agent)
            self.assertTrue(os.stat(agent).st_mode & stat.S_ISGID)
            self.assertEqual(os.stat(agent).st_gid, os.stat(parent).st_gid)
            for name in os.listdir(agent):
                self.assertEqual(os.stat(os.path.join(agent, name)).st_gid, os.stat(agent).st_gid, name)
                self.assertEqual(os.stat(os.path.join(agent, name)).st_mode & 0o777, 0o660, name)
            steps.remove_agent_dir(agent)

    def test_a_run_uses_both_dirs_and_removes_them(self):
        seen = {}

        class Run(RunTest):
            pass
        test = Run()
        orig = pi.PiSteps.launch_pi

        def spy(self, workdir, worktree, number, argv, audit, sent):
            ext, agent = argv[argv.index("-e") + 1], argv[1].split("=", 1)[1]
            seen.update(ext=ext, agent=agent, guard_exists=os.path.isdir(os.path.dirname(ext)),
                        agent_exists=os.path.isdir(agent), prompt=argv[argv.index("--system-prompt") + 1])
            return orig(self, workdir, worktree, number, argv, audit, sent)
        pi.PiSteps.launch_pi = spy
        try:
            test.run_issue(PI_BODY % 7)
        finally:
            pi.PiSteps.launch_pi = orig
        self.assertTrue(seen["guard_exists"] and seen["agent_exists"])
        self.assertNotEqual(os.path.dirname(seen["ext"]), seen["agent"])
        self.assertEqual(os.path.dirname(seen["prompt"]), os.path.dirname(seen["ext"]))
        self.assertFalse(os.path.lexists(seen["agent"]))
        self.assertFalse(os.path.lexists(os.path.dirname(seen["ext"])))


class RunTest(unittest.TestCase):
    def routes(self, body):
        return {("GET", "repos/o/r/issues?"): [dict(issue(7, [mvi.APPROVED]), body=body)],
                ("GET", "repos/o/r/issues/7/timeline"): [labeled("upiscium")],
                ("GET", "repos/o/r/pulls?"): [], ("GET", "repos/o/r/labels"): [],
                ("POST", "repos/o/r/pulls"): {"number": 70, "html_url": "https://x/pull/70"},
                ("GET", "repos/o/r"): {"default_branch": "main"}, ("POST", "graphql"): edited(None)}

    def run_issue(self, body, info="/nix/store/x/bin/pi\n1.6.0\n", shown="1.6.0\n", events=EVENTS):
        outputs = {"--version": shown, "--mode json": events, "stream-json": json.dumps(
            {"type": "result", "is_error": False, "result": "done\nstatus: COMPLETED"}),
            "diff --cached --name-only": " M a.py", "rev-parse HEAD": "abc123\n"}
        runner = FakeRunner(self.routes(body), outputs=outputs)
        with tempfile.TemporaryDirectory() as tmp:
            worker = mvi.Worker("o/r", run=runner, log=lambda _: None)
            if info is not None:
                path = os.path.join(tmp, "pi")
                with open(path, "w") as handle:
                    handle.write(info)
                worker.pi_info_path = path
            else:
                worker.pi_info_path = os.path.join(tmp, "missing")
            code = worker.run_once(["upiscium"], tmp)
        return runner, code

    def sudo(self, runner):
        return [args for args, _, _ in runner.calls if args[0] == "sudo"]

    def comments(self, runner):
        return [b["body"] for b in runner.api_calls("POST", "repos/o/r/issues/7/comments")]

    def test_a_pi_issue_runs_pi_with_the_safety_flags(self):
        runner, code = self.run_issue(PI_BODY % 7)
        self.assertEqual(code, 0)
        launched = [a for a in self.sudo(runner) if "--mode" in a]
        self.assertEqual(len(launched), 1)
        for flag in ("-ne", "-na", "-nc", "--no-mcp", "--offline", "--no-session"):
            self.assertIn(flag, launched[0])
        self.assertIn(mvi.IMPLEMENTED, runner.added_labels())
        self.assertFalse([a for a in self.sudo(runner) if "stream-json" in a])  # Claude did not run

    def test_another_version_is_never_started(self):
        runner, code = self.run_issue(PI_BODY % 7, shown="1.10.0\n")
        self.assertEqual(code, 1)
        self.assertFalse([a for a in self.sudo(runner) if "--mode" in a])
        self.assertIn(mvi.BLOCKED, runner.added_labels())
        self.assertIn("not the pinned", self.comments(runner)[-1])

    def test_a_missing_info_file_blocks(self):
        runner, code = self.run_issue(PI_BODY % 7, info=None)
        self.assertEqual(code, 1)
        self.assertFalse(self.sudo(runner))
        self.assertIn(mvi.BLOCKED, runner.added_labels())

    def test_a_run_without_agent_settled_is_blocked(self):
        cut = "\n".join(EVENTS.splitlines()[:-1])
        runner, _ = self.run_issue(PI_BODY % 7, events=cut)
        self.assertIn(mvi.BLOCKED, runner.added_labels())
        self.assertNotIn(mvi.IMPLEMENTED, runner.added_labels())

    def test_a_run_without_a_status_line_or_with_broken_json_is_blocked(self):
        for events in (EVENTS.replace("status: COMPLETED", "ok"), EVENTS + "\n{broken"):
            runner, _ = self.run_issue(PI_BODY % 7, events=events)
            self.assertIn(mvi.BLOCKED, runner.added_labels())
            self.assertNotIn(mvi.IMPLEMENTED, runner.added_labels())

    def test_an_issue_without_the_heading_runs_on_claude_whatever_pi_is(self):  # AC5
        for info, shown in ((None, ""), ("/x/pi\n1.6.0\n", "9.9.9\n")):
            runner, code = self.run_issue(TEST_BODY % 7, info=info, shown=shown)
            self.assertEqual(code, 0)
            self.assertTrue([a for a in self.sudo(runner) if "stream-json" in a])
            self.assertFalse([a for a in self.sudo(runner) if "--mode" in a or "--version" in a])

    def test_the_heading(self):
        self.assertEqual(issue_mod.executor("x\n### 実行役：pi\n"), "pi")
        self.assertEqual(issue_mod.executor("### Executor: pi"), "pi")
        for body in (None, "", "実行役：pi", "### 実行役：claude", "### 実行役：pip", "`### 実行役：pi`"):
            self.assertEqual(issue_mod.executor(body), "claude", body)


class ModuleTest(unittest.TestCase):
    def test_the_module_writes_the_pinned_pi_only_when_asked(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "module.nix"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("piPackage", text)
        self.assertIn("default = null;", text.split("piPackage = ")[1].split("targets")[0])
        self.assertIn('"kagari-mvi/pi".text = "${cfg.piPackage}/bin/pi\\n${cfg.piPackage.version}\\n"', text)
        self.assertIn("cfg.piPackage != null", text)

    def test_the_start_prompt_leaves_room_below_the_input_limit(self):
        import kagari_mvi_exec as ex
        import kagari_mvi_tsumgi as ts
        start = ts.estimate_tokens(ex.AGENT_RULES.format(test="t")) + pi.TOOLS_TOKENS
        self.assertLess(start, ts.INPUT_TOKEN_LIMIT // 2)


if __name__ == "__main__":
    unittest.main()
