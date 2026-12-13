from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_AGENTS = ROOT / "components" / "agent-core" / ".opencode" / "agents"
ROLES = {
    "build",
    "plan",
    "task-orchestrator",
    "maintenance-orchestrator",
    "architect",
    "security-reviewer",
    "reviewer",
    "investigator",
    "general",
    "explore",
    "scout",
    "verifier",
}


def frontmatter(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n", text, flags=re.DOTALL)
    if not match:
        raise AssertionError(f"missing frontmatter: {path}")
    return match.group(1)


def metadata_value(metadata: str, key: str) -> str:
    values = re.findall(rf"(?m)^{re.escape(key)}:\s*(.*?)\s*$", metadata)
    if len(values) != 1:
        raise AssertionError(f"expected exactly one {key} field; found {len(values)}")
    return values[0]


class RoleReasoningContractTest(unittest.TestCase):
    def test_source_role_set_matches_exact_policy(self) -> None:
        source_roles = {path.stem for path in CORE_AGENTS.glob("*.md")}
        self.assertEqual(source_roles, ROLES)

    def test_no_role_hard_codes_a_model_or_reasoning_effort(self) -> None:
        for role in sorted(ROLES):
            with self.subTest(role=role):
                metadata = frontmatter(CORE_AGENTS / f"{role}.md")
                self.assertNotRegex(metadata, r"(?m)^model:")
                self.assertNotRegex(metadata, r"(?m)^reasoningEffort:")


if __name__ == "__main__":
    unittest.main()
