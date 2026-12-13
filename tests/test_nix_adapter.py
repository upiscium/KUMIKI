from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class NixAdapterContractTest(unittest.TestCase):
    def test_stable_project_api(self) -> None:
        text = (ROOT / "components" / "adapters" / "nix" / "just" / "project" / "mod.just").read_text()
        for recipe in ("doctor:", "eval:", "format-check:", "lint:", "test:", "build:", "check:"):
            self.assertIn(recipe, text)
        self.assertIn("nix build --no-link", text)
        self.assertNotIn("nix store delete", text)
        self.assertNotIn("switch", text)

    def test_opencode_only_allows_guarded_eval(self) -> None:
        cfg = json.loads((ROOT / "components" / "agent-core" / "opencode.json").read_text())
        bash = cfg["permission"]["bash"]
        self.assertEqual(bash["just project::eval"], "allow")
        self.assertNotIn("nix *", {key for key, value in bash.items() if value == "allow"})


if __name__ == "__main__":
    unittest.main()
