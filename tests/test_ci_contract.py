from __future__ import annotations

import contextlib
import io
import re
import shlex
import unittest
from pathlib import Path

from tools import ci_contract_runner, kagari_v010_ci_packages

ROOT = Path(__file__).resolve().parents[1]

WORKFLOW = ROOT / ".github" / "workflows" / "template-ci.yml"
TOOL_PARSERS = {
    "ci_contract_runner": ci_contract_runner.build_parser,
    "kagari_v010_ci_packages": kagari_v010_ci_packages.build_parser,
}
TOOL_CALL = re.compile(r"python3 tools/(ci_contract_runner|kagari_v010_ci_packages)\.py\b(.*)")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def workflow_steps(text: str) -> list[dict]:
    """Minimal line-based reader (no YAML library): [{job, run, uses, path}]."""
    steps: list[dict] = []
    job = None
    in_jobs = False
    lines = text.splitlines()
    i = 0
    current = None
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if _indent(line) == 0 and stripped:
            in_jobs = stripped == "jobs:"
        elif in_jobs and _indent(line) == 2 and stripped.endswith(":") and not stripped.startswith("#"):
            job = stripped[:-1]
        elif in_jobs and re.match(r"\s{6}- ", line):
            current = {"job": job, "run": None, "uses": None, "path": None}
            steps.append(current)
            line = " " * 8 + line.lstrip()[2:]
            stripped = line.strip()
        if current is not None and in_jobs and stripped and not stripped.startswith("#"):
            m = re.match(r"(run|uses|path):\s*(.*)$", stripped)
            if m and _indent(line) == 8 and m.group(1) != "path" or (m and m.group(1) == "path" and _indent(line) == 10):
                key, value = m.group(1), m.group(2)
                if key == "run" and value in (">-", "|", ">", "|-"):
                    block = []
                    base = _indent(line)
                    while i + 1 < len(lines) and (not lines[i + 1].strip() or _indent(lines[i + 1]) > base):
                        i += 1
                        block.append(lines[i].strip())
                    block = [b for b in block if b]
                    value = " ".join(block) if value.startswith(">") else "\n".join(block)
                current[key] = value
        i += 1
    return steps


def _substitute(text: str) -> str:
    text = text.replace("${{ matrix.shard }}", "0").replace("${{ runner.temp }}", "/tmp/runner")
    text = re.sub(r"\$\{\{.*?\}\}", "placeholder", text)
    text = text.replace("$KAGARI_CI_SHARD", "0").replace("${KAGARI_CI_SHARD}", "0")
    text = text.replace("$RUNNER_TEMP", "/tmp/runner").replace("${RUNNER_TEMP}", "/tmp/runner")
    return re.sub(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", "/tmp/placeholder", text)


def tool_calls(text: str) -> list[dict]:
    calls = []
    for step in workflow_steps(text):
        if not step["run"]:
            continue
        for command in step["run"].replace("\\\n", " ").splitlines():
            m = TOOL_CALL.search(command)
            if not m:
                continue
            tokens = shlex.split(_substitute(m.group(2)))
            for n, token in enumerate(tokens):
                if re.match(r"^\d*>", token):
                    tokens = tokens[:n]
                    break
            calls.append({"job": step["job"], "tool": m.group(1), "argv": tokens})
    return calls


def check_workflow_commands(text: str) -> int:
    """Parse every tools/ call with the real parser; check artifact paths."""
    calls = tool_calls(text)
    if not calls:
        raise AssertionError("no tools/ command found in workflow")
    steps = workflow_steps(text)
    for call in calls:
        stderr = io.StringIO()
        try:
            with contextlib.redirect_stderr(stderr):
                args = TOOL_PARSERS[call["tool"]]().parse_args(call["argv"])
        except SystemExit:
            raise AssertionError(f"{call['tool']} {call['argv']}: {stderr.getvalue().strip()}") from None
        if call["tool"] != "ci_contract_runner":
            continue
        operation, field, artifact = {
            "reconcile": ("reconcile", "reports", "actions/download-artifact"),
            "run": ("run", "report", "actions/upload-artifact"),
        }.get(args.operation, (None, None, None))
        if operation is None:
            continue
        expected = [
            _substitute(s["path"]) for s in steps
            if s["job"] == call["job"] and s["uses"] and s["uses"].startswith(artifact) and s["path"]
        ]
        value = getattr(args, field)
        if value is None or value not in expected:
            raise AssertionError(f"{operation} --{field} {value!r} != {artifact} path {expected}")
    return len(calls)


class CiContractTest(unittest.TestCase):
    def test_ci_covers_all_generated_language_adapters(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "template-ci.yml").read_text(encoding="utf-8")
        self.assertIn("python3 tools/ci_contract_runner.py verify", workflow)
        self.assertIn("shard: [0, 1, 2, 3, 4, 5, 6, 7]", workflow)
        self.assertIn("python3 tools/ci_contract_runner.py run", workflow)
        self.assertIn("python3 tools/ci_contract_runner.py reconcile", workflow)
        self.assertIn("actions/upload-artifact@v4", workflow)
        self.assertIn("actions/download-artifact@v4", workflow)
        self.assertIn("timeout-minutes: 75", workflow)
        self.assertIn("if: ${{ !cancelled() }}", workflow)
        self.assertIn('test "$PYTHON_RESULT" = success', workflow)
        self.assertIn('test "$SUPPORT_RESULT" = success', workflow)

    def test_ci_has_read_only_repository_permission(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "template-ci.yml").read_text(encoding="utf-8")
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertNotIn("contents: write", workflow)

    def test_depth2_ask_result_is_not_claimed_pass(self) -> None:
        document = (ROOT / "docs" / "opencode-depth2-ask-smoke.md").read_text(encoding="utf-8")
        self.assertIn("PASS / FAIL / INCOMPLETE", document)
        status_section = document.split("## Status", 1)[1].split("## Purpose", 1)[0]
        status_lines = [line.strip() for line in status_section.splitlines() if line.strip()]
        self.assertTrue(status_lines)
        self.assertTrue(status_lines[0].startswith("UNVERIFIED"), status_lines[0])

    def test_workflow_tool_commands_parse_with_real_parsers(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertGreaterEqual(check_workflow_commands(text), 5)
        tools = {c["tool"] for c in tool_calls(text)}
        self.assertEqual(tools, set(TOOL_PARSERS))

    def test_workflow_without_reports_argument_fails(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        broken = re.sub(r"\n\s*--reports [^\n]*", "", text)
        self.assertNotEqual(broken, text)
        with self.assertRaises(AssertionError):
            check_workflow_commands(broken)

    def test_workflow_artifact_paths_must_match_arguments(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        download = text.replace("contract-evidence\n", "other-evidence\n")
        self.assertNotEqual(download, text)
        with self.assertRaises(AssertionError):
            check_workflow_commands(download)
        upload = text.replace("path: ${{ runner.temp }}/contract-shard-", "path: ${{ runner.temp }}/other-shard-")
        self.assertNotEqual(upload, text)
        with self.assertRaises(AssertionError):
            check_workflow_commands(upload)

    def test_workflow_without_tool_commands_fails(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8").replace("python3 tools/", "python3 other/")
        with self.assertRaises(AssertionError):
            check_workflow_commands(text)

    def test_parser_arguments_are_unchanged(self) -> None:
        build = ci_contract_runner.build_parser
        self.assertEqual(build().parse_args(["verify"]).expect_count, None)
        args = build().parse_args(["run", "--shard", "3", "--report", "r.json"])
        self.assertEqual((args.operation, args.shard, args.report), ("run", 3, "r.json"))
        self.assertEqual(build().parse_args(["reconcile", "--reports", "d"]).reports, "d")
        for bad in (["reconcile"], ["run"], []):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                build().parse_args(bad)
        packages = kagari_v010_ci_packages.build_parser().parse_args(["--shard", "1", "--requirements-only"])
        self.assertEqual((packages.shard, packages.requirements_only), (1, True))


if __name__ == "__main__":
    unittest.main()
