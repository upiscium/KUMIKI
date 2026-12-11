"""CI workflow checks (#635): .github/workflows/kagari-mvi.yml runs every MVI test.

The workflow is read with a small parser for the YAML subset it uses (block mappings,
block lists, `[a, b]` lists, `|` blocks), so the check needs only the standard library.
"""
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WORKFLOW = os.path.join(HERE, "..", "..", ".github", "workflows", "kagari-mvi.yml")
TEST_COMMAND = "python3 components/kagari-mvi/test_kagari_mvi.py"


def _scalar(text):
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        return [_scalar(part) for part in text[1:-1].split(",") if part.strip()]
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text


def parse_yaml(text):
    """Parse the block-style YAML subset used by the workflow into dicts, lists and strings."""
    lines = []
    for raw in text.split("\n"):
        stripped = raw.strip()
        if stripped and not stripped.startswith("#"):
            lines.append((len(raw) - len(raw.lstrip(" ")), raw))
        elif not stripped:
            lines.append((None, raw))
    value, _ = _block(lines, 0, 0)
    return value


def _skip_blank(lines, i):
    while i < len(lines) and lines[i][0] is None:
        i += 1
    return i


def _block(lines, i, indent):
    i = _skip_blank(lines, i)
    if i >= len(lines) or lines[i][0] < indent:
        return None, i
    indent = lines[i][0]
    if lines[i][1].strip().startswith("- "):
        return _list(lines, i, indent)
    return _mapping(lines, i, indent)


def _list(lines, i, indent):
    items = []
    while True:
        i = _skip_blank(lines, i)
        if i >= len(lines) or lines[i][0] != indent or not lines[i][1].strip().startswith("- "):
            return items, i
        # Treat "- key: value" as a mapping whose first key sits two columns further in.
        lines[i] = (indent + 2, " " * (indent + 2) + lines[i][1].strip()[2:])
        item, i = _mapping(lines, i, indent + 2)
        items.append(item)


def _mapping(lines, i, indent):
    result = {}
    while True:
        i = _skip_blank(lines, i)
        if i >= len(lines) or lines[i][0] != indent:
            return result, i
        key, _, rest = lines[i][1].strip().partition(":")
        rest = rest.strip()
        i += 1
        if rest == "|":
            body = []
            while i < len(lines) and (lines[i][0] is None or lines[i][0] > indent):
                body.append(lines[i][1])
                i += 1
            while body and not body[-1].strip():
                body.pop()
            cut = min(len(b) - len(b.lstrip(" ")) for b in body if b.strip())
            result[key] = "\n".join(b[cut:] for b in body) + "\n"
        elif rest:
            result[key] = _scalar(rest)
        else:
            result[key], i = _block(lines, i, indent + 1)


def load_workflow():
    with open(WORKFLOW, encoding="utf-8") as handle:
        return parse_yaml(handle.read())


class ParserTest(unittest.TestCase):
    def test_subset(self):
        got = parse_yaml("a:\n  b: [x, 'y']\n  c:\n# note\nd:\n  - k: 1\n    r: |\n      one\n        two\n  - k: 2\n")
        self.assertEqual(got, {"a": {"b": ["x", "y"], "c": None},
                               "d": [{"k": "1", "r": "one\n  two\n"}, {"k": "2"}]})

    def test_matches_pyyaml_when_installed(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed")
        with open(WORKFLOW, encoding="utf-8") as handle:
            text = handle.read()
        expected = yaml.safe_load(text)
        expected["on"] = expected.pop(True)  # YAML 1.1 reads the bare key `on` as true

        def strings(value):
            if isinstance(value, dict):
                return {k: strings(v) for k, v in value.items()}
            if isinstance(value, list):
                return [strings(v) for v in value]
            return value if value is None else str(value)
        self.assertEqual(parse_yaml(text), strings(expected))


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.workflow = load_workflow()
        self.job = self.workflow["jobs"]["kagari-mvi"]
        self.runs = [step.get("run", "") for step in self.job["steps"]]

    def test_triggers_are_pull_request_and_push_to_main(self):
        on = self.workflow["on"]
        self.assertEqual(sorted(on), ["pull_request", "push"])
        self.assertIsNone(on["pull_request"])
        self.assertEqual(on["push"], {"branches": ["main"]})

    def test_permissions_are_contents_read_only(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.job)

    def test_only_job_is_kagari_mvi_on_ubuntu_latest(self):
        self.assertEqual(list(self.workflow["jobs"]), ["kagari-mvi"])
        self.assertEqual(self.job["name"], "kagari-mvi")
        self.assertEqual(self.job["runs-on"], "ubuntu-latest")

    def test_checks_out_then_runs_the_test_command_last(self):
        self.assertTrue(self.job["steps"][0]["uses"].startswith("actions/checkout@"))
        self.assertEqual(self.runs[-1].strip(), TEST_COMMAND)
        self.assertEqual(sum(TEST_COMMAND in run for run in self.runs), 1)
        for step in self.job["steps"]:
            self.assertNotIn("continue-on-error", step)

    def test_required_commands_are_checked_before_the_tests(self):
        check = [run for run in self.runs[:-1] if "command -v" in run]
        self.assertEqual(len(check), 1)
        self.assertIn("set -euo pipefail", check[0])
        self.assertIn("for cmd in python3 git flock; do", check[0])
        self.assertIn("exit 1", check[0])

    def test_command_check_fails_without_flock_and_passes_with_it(self):
        check = next(run for run in self.runs[:-1] if "command -v" in run)
        bash = shutil.which("bash")
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("python3", "git", "flock"):
                found = shutil.which(name)
                if found is None:
                    self.skipTest("%s is not installed here" % name)
                os.symlink(found, os.path.join(tmp, name))
            run = lambda: subprocess.run([bash, "-c", check], env={"PATH": tmp},
                                         capture_output=True, text=True)
            self.assertEqual(run().returncode, 0)
            os.remove(os.path.join(tmp, "flock"))
            missing = run()
            self.assertEqual(missing.returncode, 1)
            self.assertIn("flock is not installed", missing.stdout)


if __name__ == "__main__":
    unittest.main()
