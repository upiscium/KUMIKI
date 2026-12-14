"""Root README checks (Issue #676): the 8 sections, no old usage outside Ended support,
links that resolve, and the English/Japanese pair linking each other."""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SECTIONS = ["What KUMIKI is", "Ended support", "Layout", "Develop KUMIKI",
            "KAGARI MVI", "Source Guard", "Tests and CI", "ADRs"]
OLD = ["agent-core::", "template::", "runtime::", "nix flake init -t", "project::bootstrap",
       ".automation/", "opencode"]
FILES = ["README.md", "README.ja.md"]


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


def sections(text):
    """Map each `## ` heading to its body."""
    parts = re.split(r"^## (.*)$", text, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


class RootReadmeTest(unittest.TestCase):
    def test_has_the_eight_sections_in_order(self):
        for name in FILES:
            heads = list(sections(read(name)))
            found = [next((i for i, h in enumerate(heads) if h.startswith(s)), None) for s in SECTIONS]
            with self.subTest(file=name):
                self.assertNotIn(None, found)
                self.assertEqual(found, sorted(found))

    def test_old_usage_only_in_ended_support(self):
        for name in FILES:
            for head, body in sections(read(name)).items():
                if head.startswith("Ended support"):
                    continue
                for term in OLD:
                    with self.subTest(file=name, section=head, term=term):
                        self.assertNotIn(term, body.lower())

    def test_relative_links_exist(self):
        for name in FILES:
            for target in re.findall(r"\]\(([^)]+)\)", read(name)):
                if re.match(r"[a-z]+:", target):
                    continue
                with self.subTest(file=name, link=target):
                    self.assertTrue(os.path.isfile(os.path.join(ROOT, target.split("#")[0])))

    def test_readmes_link_each_other(self):
        self.assertIn("](README.ja.md)", read("README.md").split("\n")[0])
        self.assertIn("](README.md)", read("README.ja.md").split("\n")[0])

    def test_flake_description(self):
        self.assertIn('description = "KUMIKI: KAGARI MVI and the Source Guard";', read("flake.nix"))


if __name__ == "__main__":
    unittest.main()
