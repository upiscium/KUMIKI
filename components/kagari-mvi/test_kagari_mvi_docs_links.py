"""docs/ keeps only the live documents, and its relative links resolve (Issue #677)."""
import glob
import os
import re
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
DOCS = os.path.join(ROOT, "docs")
LINK = re.compile(r"\]\(([^)\s]+)\)")


def broken(path):
    out = []
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    for target in LINK.findall(text):
        if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
            continue
        rel = target.split("#")[0]
        if rel and not os.path.exists(os.path.normpath(os.path.join(os.path.dirname(path), rel))):
            out.append(target)
    return out


class DocsTest(unittest.TestCase):
    def test_only_live_non_adr_docs_remain(self):
        names = sorted(n for n in os.listdir(DOCS) if n != "adr")
        self.assertEqual(names, ["source-authority-locator.md", "source-collaboration.md"])

    def test_relative_links_in_docs_resolve(self):
        # ADR-0015 is excluded: its links to deleted docs are fixed in 6c.
        for path in glob.glob(os.path.join(DOCS, "**", "*.md"), recursive=True):
            if os.path.basename(path).startswith("0015-"):
                continue
            with self.subTest(file=os.path.relpath(path, ROOT)):
                self.assertEqual(broken(path), [])

    def test_source_collaboration_has_no_stale_names(self):
        with open(os.path.join(DOCS, "source-collaboration.md"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertNotIn("github:upiscium/Templates", text)
        self.assertNotIn("pre-v4 AgentCore", text)

    def test_adr_readme_is_current(self):
        with open(os.path.join(DOCS, "adr", "README.md"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertNotIn("VERSION 3 のまま", text)
        for n in ("0002", "0004", "0005", "0006", "0012"):
            row = next(l for l in text.splitlines() if l.startswith("| [%s " % n))
            self.assertIn("（ADR-0015 で終了／置き換え）", row)


if __name__ == "__main__":
    unittest.main()
