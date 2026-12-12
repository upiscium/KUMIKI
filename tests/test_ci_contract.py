from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CiContractTest(unittest.TestCase):
    def test_ci_runs_contract_runner_shards(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "template-ci.yml").read_text(encoding="utf-8")
        self.assertIn("python3 tools/ci_contract_runner.py verify", workflow)
        self.assertIn("shard: [0, 1, 2, 3, 4, 5, 6, 7]", workflow)
        self.assertIn("python3 tools/ci_contract_runner.py run", workflow)
        self.assertIn("python3 tools/ci_contract_runner.py reconcile", workflow)
        self.assertIn("actions/upload-artifact@v4", workflow)
        self.assertIn("actions/download-artifact@v4", workflow)
        self.assertIn("timeout-minutes: 75", workflow)
        self.assertIn("needs: [python-contracts, contract-support", workflow)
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


if __name__ == "__main__":
    unittest.main()
