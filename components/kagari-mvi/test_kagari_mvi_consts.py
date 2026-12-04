"""#593: the named numbers keep their values, and no module spells them out again."""
import ast
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kagari_mvi_consts as consts  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = sorted(n for n in os.listdir(HERE) if n.endswith(".py") and not n.startswith("test_")
                 and n not in ("kagari_mvi_testkit.py", "kagari_mvi_consts.py"))


def code_of(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as handle:
        return handle.read()


class ConstantValuesTest(unittest.TestCase):
    def test_every_constant_keeps_its_original_value(self):
        want = {"USAGE_LIMIT_EXIT": 3, "TIMEOUT_EXIT": 124, "NOT_FOUND_EXIT": 127, "OUTER_GRACE_SECONDS": 60,
                "KILL_GRACE_SECONDS": 10, "RUN_TOKEN_BYTES": 8, "GRANT_ID_BYTES": 4, "BLOCK_PREFIX": "BLOCK ",
                "MIN_FIXED_DIRS": 2, "GRANT_DAYS_DEFAULT": 30, "LISTED_COMMAND_FACTOR": 2, "SHELL_MAX_DEPTH": 5,
                "MAX_ISSUES_DEFAULT": 3, "HELP_TIMEOUT_SECONDS": 60, "LOGIN_WARN_DAYS": 7,
                "SECONDS_PER_DAY": 86400, "MS_PER_SECOND": 1000.0, "MAX_SLOTS": 16, "MAX_WORKERS": 8}
        have = {k: v for k, v in vars(consts).items() if k.isupper()}
        self.assertEqual(have, want)

    def test_the_old_per_module_names_are_the_same_values(self):
        import kagari_mvi_batch, kagari_mvi_limit, kagari_mvi_service, kagari_mvi_slots
        self.assertEqual(kagari_mvi_batch.USAGE_LIMIT, 3)
        self.assertEqual(kagari_mvi_limit.LIMIT_EXIT_CODE, 3)
        self.assertEqual(kagari_mvi_service.MAX_WORKERS, 8)
        self.assertEqual(kagari_mvi_slots.MAX_SLOTS, 16)

    def test_safety_valves_are_documented_as_not_capacity(self):
        self.assertIn("NOT the capacity", code_of("kagari_mvi_consts.py"))
        with open(os.path.join(HERE, "README.md"), encoding="utf-8") as handle:
            readme = handle.read()
        for word in ("MAX_SLOTS", "MAX_WORKERS", "容量ではありません"):
            self.assertIn(word, readme)


class NoRepeatedLiteralTest(unittest.TestCase):
    """Each named number must not reappear as a bare literal next to the code that it names."""

    FORBIDDEN = [  # (file, regex of the old spelling)
        ("kagari_mvi_exec.py", r"AGENT_TIMEOUT \+ \d|TEST_TIMEOUT \+ \d|timeout -k \d|token_hex\(\d|line\[6:\]|"
                               r"CommandError\(args, 12[47]|\"timeout\", \"-k\", \"\d"),
        ("kagari_mvi_ledger.py", r"token_hex\(\d|fixed < \d|default=30"),
        ("kagari_mvi_declared.py", r"MAX_LISTED \* \d"),
        ("kagari_mvi_shell.py", r"depth > \d"),
        ("kagari_mvi.py", r"default=3\b|1-16|1\.\.8"),
        ("kagari_mvi_batch.py", r"USAGE_LIMIT = \d"),
        ("kagari_mvi_limit.py", r"EXIT_CODE = \d"),
        ("kagari_mvi_creds.py", r"timeout=60|1000\.0|7 \* 86400|// 86400"),
        ("kagari_mvi_host.py", r"<= 16|to 16"),
        ("kagari_mvi_service.py", r"-eq 3\b|\[1-8\]|MAX_WORKERS = \d|=\s*8\b"),
        ("kagari_mvi_slots.py", r"MAX_SLOTS = \d"),
    ]

    def test_old_spellings_are_gone(self):
        for name, pattern in self.FORBIDDEN:
            with self.subTest(file=name):
                code = "\n".join(l for l in code_of(name).splitlines() if not l.lstrip().startswith("#"))
                self.assertIsNone(re.search(pattern, code), "%s still spells a named number" % name)

    def test_the_scan_catches_a_reintroduced_literal(self):
        self.assertIsNotNone(re.search(self.FORBIDDEN[0][1], "timeout=AGENT_TIMEOUT + 60"))

    def test_constants_module_parses_and_imports_nothing(self):
        tree = ast.parse(code_of("kagari_mvi_consts.py"))
        self.assertFalse([n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))])
        self.assertTrue(SOURCES)


if __name__ == "__main__":
    unittest.main()
