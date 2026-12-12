"""Checks .github/workflows/kagari-mvi.yml (#635). Stdlib only, so the file is read as text."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "kagari-mvi.yml")
README = os.path.join(HERE, "README.md")


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def block(text, header):
    """Lines indented under a line that is exactly `header` (a top-level key)."""
    lines = text.split("\n")
    start = lines.index(header)
    out = []
    for line in lines[start + 1:]:
        if line.strip() and not line.startswith(" "):
            break
        out.append(line)
    return out


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.text = read(WORKFLOW)

    def test_triggers_are_pull_request_and_push_to_main(self):
        on = [l.rstrip() for l in block(self.text, "on:") if l.strip()]
        self.assertEqual(on, ["  pull_request:", "  push:", "    branches: [main]"])

    def test_permissions_are_contents_read_only(self):
        perms = [l.strip() for l in block(self.text, "permissions:") if l.strip()]
        self.assertEqual(perms, ["contents: read"])

    def test_job_runs_the_tests_on_ubuntu_latest(self):
        jobs = block(self.text, "jobs:")
        self.assertIn("  kagari-mvi:", jobs)
        body = "\n".join(jobs)
        self.assertEqual(len(re.findall(r"^  [\w-]+:\s*$", body, re.M)), 1)
        self.assertIn("    name: kagari-mvi", jobs)
        self.assertIn("    runs-on: ubuntu-latest", jobs)
        self.assertIn("      - uses: actions/checkout@v6", jobs)
        self.assertIn("        run: python3 components/kagari-mvi/test_kagari_mvi.py", jobs)

    def test_job_checks_git_and_flock_before_the_tests(self):
        body = "\n".join(block(self.text, "jobs:"))
        check = body.index("for cmd in git flock")
        self.assertIn("exit 1", body[check:body.index("python3 components")])
        self.assertLess(check, body.index("python3 components"))

    def test_readme_mentions_ci(self):
        self.assertIn(".github/workflows/kagari-mvi.yml", read(README))


if __name__ == "__main__":
    unittest.main()
