"""Declared test purposes: limits by reviewer, `untested:` kept (#606)."""
import tempfile
import unittest

import kagari_mvi_exec as ex
import kagari_mvi_parse as parse
from kagari_mvi_testkit import FakeRunner, stream


def declaration(count, width=250, untested="none"):
    items = "".join("- test_%02d: %s (AC%d)\n" % (i, "y" * width, i) for i in range(count))
    return "done\ntests:\n%suntested: %s\nstatus: COMPLETED" % (items, untested)


class PurposeLimitTest(unittest.TestCase):
    big = (parse.CLAUDE_PURPOSE_BYTES, parse.CLAUDE_PURPOSE_LINES)

    def test_a_605_sized_declaration_is_whole_for_claude_and_cut_for_tsumgi(self):  # AC1, AC4
        text = declaration(20)
        whole = parse.test_purposes(text, *self.big)
        self.assertGreater(len(whole.encode()), 5000)
        self.assertEqual(whole.count("\n- test_"), 20)
        self.assertNotIn("by the runner", whole)
        self.assertTrue(whole.endswith("untested: none"))
        small = parse.test_purposes(text)  # the default is TSUMGI's limit
        self.assertLessEqual(len(small.encode()), parse.PURPOSE_BYTES)
        self.assertIn("tests items omitted by the runner", small)
        self.assertTrue(small.endswith("untested: none"))
        self.assertEqual((parse.PURPOSE_BYTES, parse.PURPOSE_LINES), (3000, 40))
        self.assertEqual(self.big, (12000, 80))

    def test_items_are_cut_from_the_end_and_untested_stays(self):  # AC2
        out = parse.test_purposes(declaration(60, untested="real board"), *self.big)
        lines = out.splitlines()
        self.assertLessEqual(len(out.encode()), 12000)
        self.assertEqual(lines[1], "- test_00: " + "y" * 250 + " (AC0)")
        self.assertRegex(lines[-2], r"^\((\d+) tests items omitted by the runner\)$")
        kept = len(lines) - 3
        self.assertEqual(lines[-2], "(%d tests items omitted by the runner)" % (60 - kept))
        self.assertEqual(lines[-1], "untested: real board")
        self.assertIn("- test_%02d:" % (kept - 1), lines[-3])

    def test_a_long_untested_is_cut_alone_and_says_so(self):  # AC3
        out = parse.test_purposes(declaration(3, untested="u" * 3000), *self.big)
        self.assertEqual(out.count("\n- test_"), 3)
        note = out.split("untested: ", 1)[1]
        self.assertEqual(note, "u" * 1000 + " (truncated by the runner)")
        self.assertNotIn("omitted", out)

    def test_short_declaration_is_unchanged(self):  # AC7
        text = "tests:\n- a: b (AC1)\n- c: d (AC2)\nuntested: x\nstatus: COMPLETED"
        for limits in ((), self.big):
            self.assertEqual(parse.test_purposes(text, *limits), "tests:\n- a: b (AC1)\n- c: d (AC2)\nuntested: x")

    def test_the_runner_picks_the_limit_by_reviewer(self):  # AC1, AC4
        for reviewer, whole in (("claude", True), ("tsumgi", False)):
            runner = FakeRunner({})
            runner.reviewer = reviewer
            runner.claude = "claude"
            runner.slug = "o/r"
            runner.run = lambda *a, **k: stream(declaration(20))
            runner.as_agent = lambda cwd, argv, mark, login=True: argv
            runner.denied = runner.used = []
            with tempfile.TemporaryDirectory() as tmp:
                outcome = ex.AgentSteps.launch_claude(runner, tmp, tmp, "x", "Read", {}, "rules", "p")
            self.assertEqual("omitted by the runner" not in outcome["purposes"], whole, reviewer)

    def test_review_input_says_the_declaration_was_cut(self):  # AC5
        for report, cut in (("tests:\n- a\n(3 tests items omitted by the runner)\nuntested: x", True),
                            ("tests:\n- a\nuntested: x (truncated by the runner)", True),
                            ("tests:\n- a\nuntested: x", False)):
            runner = FakeRunner({})
            runner.reviewer = "tsumgi"
            seen = []
            runner.run_tsumgi_review = lambda w, n, c, prompt, extra="": seen.append(prompt) or {"text": ""}
            ex.AgentSteps.run_review(runner, "w", "r", 1, ["c"], "diff", report)
            self.assertEqual("do not answer TESTS: PASS" in seen[0], cut)
        self.assertIn("UNKNOWN if there is no declaration or you cannot tell", " ".join(ex.REVIEW_RULES.split()))

    def test_agent_rules_ask_for_short_items(self):  # AC6
        rules = " ".join(ex.AGENT_RULES.split())
        self.assertIn("one line of at most 200 characters", rules)
        self.assertIn("group them per acceptance criterion", rules)


if __name__ == "__main__":
    unittest.main()
