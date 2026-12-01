"""Tests for permissions declared in an Issue body (#431): snapshot only, hook, blocking, comments."""
import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_declared as dec  # noqa: E402
import kagari_mvi_ledger as led  # noqa: E402
from kagari_mvi_testkit import TEST_BODY, FakeRunner, edited, issue, labeled  # noqa: E402

NOW = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)


def body(*lines, heading="### 追加で許可する操作"):
    return TEST_BODY % 7 + "\n" + heading + "\n" + "\n".join(lines) + "\n"


def snapshot(text, number=7, ledger_file=None):
    with tempfile.TemporaryDirectory() as tmp:
        path = ledger_file or os.path.join(tmp, "ledger.json")
        worker = mvi.Worker("o/r", run=FakeRunner({}), log=lambda _: None, ledger_path=path)
        grants, audit = os.path.join(tmp, "g.json"), os.path.join(tmp, "a.jsonl")
        worker.write_grants(grants, audit, number, text)
        return json.load(open(grants, encoding="utf-8"))["grants"], path


def allowed(grants, command):
    return led.decide(grants, "Bash", {"command": command}, NOW)[0]


class SnapshotTest(unittest.TestCase):
    def test_declared_grants_enter_only_this_issues_snapshot_and_not_the_ledger(self):  # AC1
        text = body("- bash: ls -l", "- bash: make build *")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.json")
            led.save(path, [])
            before = open(path, encoding="utf-8").read()
            grants, _ = snapshot(text, 7, path)
            self.assertEqual([g["match"] for g in grants], ["ls -l", "make build *"])
            self.assertTrue(all(g["scope"] == "issue" and g["issue"] == 7 and g["repo"] == "o/r" for g in grants))
            self.assertEqual(open(path, encoding="utf-8").read(), before)  # the ledger file is unchanged
            self.assertEqual(led.load(path), [])
            self.assertEqual(snapshot(TEST_BODY % 7, 7, path)[0], [])  # the next run without it: nothing
            # the declaring body is read again: still nothing reaches the ledger, so no other Issue / repo gets it
            snapshot(text, 7, path)
            kept = led.load(path)
            self.assertEqual(kept, [])
            self.assertEqual(led.for_run(kept, "o/r", 7, led.utcnow()), [])
            self.assertEqual(led.for_run(grants, "o/r", 8, led.utcnow()), [])  # the scope would not apply
            self.assertEqual(led.for_run(grants, "x/y", 7, led.utcnow()), [])
            self.assertEqual(len(led.for_run(grants, "o/r", 7, led.utcnow())), 2)  # and it does for its own

    def test_english_heading_and_backticks_are_read(self):  # AC1
        text = body("- bash: `ls -l`", heading="### Additional permissions")
        self.assertEqual(dec.matches(text), ["ls -l"])

    def test_hook_allows_declared_and_denies_everything_else(self):  # AC2
        grants, _ = snapshot(body("- bash: ls -l", "- bash: make build *"))
        for command in ("ls -l", "make build x"):
            self.assertEqual(allowed(grants, command), "allow")
        self.assertIsNone(allowed(grants, "ls -a"))
        self.assertIsNone(allowed(grants, "ls -l && rm x"))
        self.assertEqual(allowed(grants, "curl http://x"), "deny")
        self.assertEqual(allowed(grants, "git push origin x"), "deny")
        self.assertEqual(allowed(grants, "ls -l; curl x"), "deny")

    def test_no_declaration_changes_nothing(self):  # AC6
        self.assertIsNone(dec.declared(TEST_BODY % 7))
        self.assertEqual(dec.report([], []), "")
        self.assertEqual(snapshot(TEST_BODY % 7)[0], [])


class UnusableTest(unittest.TestCase):
    def test_each_unusable_line_is_a_problem(self):  # AC3
        for line in ("- bash: curl http://x", "- bash: gh issue view 1", "- bash: git push origin x",
                     "- ssh: web1", "- edit: a/b/c", "- edit: /*", "- edit: /a/**", "- edit: /a/*", "- edit: /a/b/../c",
                     "- edit: /a/b/CLAUDE.md", "- edit: /a/.claude/x", "- edit:", "- edit: /a/b/c (scope=repo)", "just text", "- bash:", "- ", "-", "- bash: ls && rm x",
                     "- bash: *", "- bash: ls (scope=repo)", "- bash: ls --scope host", "- bash: ls リポジトリ全体",
                     "- bash: ls 'x"):
            with self.subTest(line=line):
                self.assertTrue(dec.problems(body(line)), line)
        self.assertFalse(dec.problems(body("- bash: ls -l", "- bash: make *")))  # bash still readable (AC4)
        self.assertFalse(dec.problems(body("- edit: /tmp/kagari-x/marker.txt", "- edit: /tmp/kagari-x/*.txt")))

    def test_edit_location_is_below_tmp_name(self):  # AC1 AC2 AC3
        for path in ("/tmp/x/marker.txt", "/tmp/x/y/marker.txt"):
            with self.subTest(path=path):
                self.assertIsNone(dec.edit_problem(path))
        for path in ("/tmp/marker.txt", "/tmp/", "/tmp", "/etc/foo.conf", "/root/a/b.txt", "/home/u/a/b.txt",
                     "/srv/kagari/x/y.txt", "/tmpx/a/b.txt", "/tmp/../etc/foo.conf", "/tmp/x/../../etc/foo.conf",
                     "/tmp/x/../y/z", "/tmp/*/b.txt", "/tmp//b.txt"):
            with self.subTest(path=path):
                self.assertTrue(dec.edit_problem(path), path)


class EditDeclarationTest(unittest.TestCase):
    PATH = "/tmp/kagari-x/marker.txt"

    def decide(self, grants, path, tool="Edit"):
        return led.decide(grants, tool, {"file_path": path}, NOW)[0]

    def test_edit_grant_is_snapshot_only(self):  # AC1
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.json")
            led.save(path, [])
            before = open(path, encoding="utf-8").read()
            grants, _ = snapshot(body("- edit: " + self.PATH, "- bash: ls -l"), 7, path)
            self.assertEqual([(g["kind"], g["match"]) for g in grants],
                             [("edit", self.PATH), ("bash", "ls -l")])
            self.assertTrue(all(g["scope"] == "issue" and g["issue"] == 7 for g in grants))
            self.assertEqual(open(path, encoding="utf-8").read(), before)
            self.assertEqual(snapshot(TEST_BODY % 7, 7, path)[0], [])
            self.assertEqual(led.for_run(grants, "o/r", 8, led.utcnow()), [])  # another Issue
            self.assertEqual(led.for_run(grants, "x/y", 7, led.utcnow()), [])  # another repository
            self.assertEqual(len(led.for_run(grants, "o/r", 7, led.utcnow())), 2)
            self.assertTrue(all(g["repo"] == "o/r" and g["issue"] == 7 for g in grants))

    def test_hook_allows_only_the_declared_path(self):  # AC2
        grants, _ = snapshot(body("- edit: " + self.PATH, "- edit: /tmp/kagari-y/*.txt"))
        for tool in ("Edit", "Write"):
            self.assertEqual(self.decide(grants, self.PATH, tool), "allow")
            self.assertEqual(self.decide(grants, "/tmp/kagari-y/a.txt", tool), "allow")
            self.assertIsNone(self.decide(grants, "/tmp/kagari-x/other.txt", tool))
            self.assertIsNone(self.decide(grants, "/tmp/kagari-y/sub/a.txt", tool))
            self.assertIsNone(self.decide(grants, "/tmp/kagari-x/../kagari-x/marker.txt", tool))
        self.assertEqual(self.decide(grants, "/tmp/kagari-x/CLAUDE.md"), "deny")
        grants, _ = snapshot(body("- edit: /tmp/kagari-x/CLAUDE.md", "- edit: /tmp/kagari-x/../a/b"))
        self.assertEqual(grants, [])  # unusable lines never become grants

    def test_edit_report_names_the_declared_operation(self):  # AC4
        self.assertEqual(dec.matches(body("- edit: " + self.PATH)), ["edit: " + self.PATH])
        text = dec.report(["edit: " + self.PATH], [{"grant": "issue-7-decl-1", "tool": "Edit",
                                                    "input": {"file_path": self.PATH}}])
        self.assertIn("actually used", text)
        self.assertGreaterEqual(text.count(self.PATH), 2)


class OwnFileAndGlobTest(unittest.TestCase):
    OWN = ("/home/k/.local/state/kagari-mvi/ledger.json", "/srv/k/wt/o__r/issue-7.grants.json",
           "/srv/k/wt/o__r/issue-7.audit.jsonl", "/srv/k/wt/o__r/ledger.json", "/opt/kagari/x/kagari_mvi_ledger.py",
           "/tmp/kagari-x/*.json", "/tmp/kagari-x/*.jsonl", "/tmp/kagari-x/ledger.js?n", "/tmp/kagari-x/[l]edger.json")

    def test_runner_own_files_are_refused(self):  # AC8
        for path in self.OWN:
            with self.subTest(path=path):
                self.assertTrue(dec.problems(body("- edit: " + path)), path)
                self.assertEqual(snapshot(body("- edit: " + path))[0], [])
        self.assertFalse(dec.problems(body("- edit: /tmp/kagari-x/notes.json")))

    def test_question_mark_and_bracket_globs(self):  # AC5
        grants, _ = snapshot(body("- edit: /tmp/kagari-x/?.txt", "- edit: /tmp/kagari-x/[ab].md"))
        self.assertEqual(len(grants), 2)
        decide = lambda path: led.decide(grants, "Edit", {"file_path": path}, NOW)[0]  # noqa: E731
        self.assertEqual(decide("/tmp/kagari-x/a.txt"), "allow")
        self.assertEqual(decide("/tmp/kagari-x/b.md"), "allow")
        for path in ("/tmp/kagari-x/ab.txt", "/tmp/kagari-x/c.md", "/tmp/kagari-x/sub/a.txt"):
            self.assertIsNone(decide(path), path)
        for line in ("- edit: /?", "- edit: /a/?.txt", "- edit: /[ab]/x.txt"):  # too broad: fewer than two fixed dirs
            self.assertTrue(dec.problems(body(line)), line)

    def test_double_and_trailing_slashes_are_refused(self):  # AC5
        for path in ("/tmp//kagari-x/marker.txt", "/tmp/kagari-x//marker.txt", "/tmp/kagari-x/", "/tmp/kagari-x//"):
            with self.subTest(path=path):
                self.assertTrue(dec.problems(body("- edit: " + path)), path)
                self.assertEqual(snapshot(body("- edit: " + path))[0], [])


class RunOnceTest(unittest.TestCase):
    def routes(self, text, edited_at=None):
        found = issue(7, [mvi.APPROVED])
        found["body"] = text
        return {("GET", "repos/o/r/issues?"): [found], ("GET", "repos/o/r/issues/7/timeline"): [labeled("upiscium")],
                ("GET", "repos/o/r/pulls?"): [], ("GET", "repos/o/r/labels"): [],
                ("POST", "repos/o/r/pulls"): {"number": 70, "html_url": "https://x/pull/70"},
                ("GET", "repos/o/r"): {"default_branch": "main"}, ("POST", "graphql"): edited(edited_at)}

    def run_worker(self, runner):
        with tempfile.TemporaryDirectory() as tmp:
            worker = mvi.Worker("o/r", run=runner, log=lambda _: None, ledger_path=os.path.join(tmp, "l.json"))
            return worker.run_once(["upiscium"], tmp)

    def comments(self, runner, number):
        return [b["body"] for b in runner.api_calls("POST", "repos/o/r/issues/%d/comments" % number)]

    def test_unusable_declarations_block_before_claude_with_next(self):  # AC3
        for line in ("- bash: curl x", "- bash: ls (scope=host)", "- ssh: web1", "garbage", "- bash:",
                     "- edit: rel/path/x", "- edit: /*", "- edit: /a/b/**", "- edit: /a/b/CLAUDE.md",
                     "- edit: /a/b/../c/d", "- edit: /tmp/marker.txt", "- edit: /etc/foo.conf",
                     "- edit: /root/a/b.txt", "- edit: /srv/kagari/x/y.txt", "- edit: /tmp/x/../../etc/foo.conf"):
            with self.subTest(line=line):
                runner = FakeRunner(self.routes(body(line)))
                self.assertEqual(self.run_worker(runner), 0)
                self.assertFalse([a for a, _, _ in runner.calls if a[0] != "gh"])  # no Claude, no git
                self.assertEqual(runner.added_labels(), [mvi.BLOCKED])
                comment = self.comments(runner, 7)[0]
                self.assertIn("blocked [HUMAN_DECISION] before start", comment)
                self.assertIn("Next:", comment)

    def test_runner_own_file_declarations_block_before_claude(self):  # #564 AC8: the Issue ends up blocked
        # Under /tmp/<name>/ so they pass the location rule (#574): only `own_file` can refuse them.
        for line in ("- edit: /tmp/x/ledger.json", "- edit: /tmp/x/issue-7.grants.json",
                     "- edit: /tmp/x/issue-7.audit.jsonl", "- edit: /tmp/x/kagari_mvi_ledger.py"):
            with self.subTest(line=line):
                runner = FakeRunner(self.routes(body(line)))
                self.assertEqual(self.run_worker(runner), 0)
                self.assertFalse([a for a, _, _ in runner.calls if a[0] != "gh"])  # no Claude, no git
                self.assertEqual(runner.added_labels(), [mvi.BLOCKED])
                comment = self.comments(runner, 7)[0]
                self.assertIn("blocked [HUMAN_DECISION] before start", comment)
                self.assertIn("Next:", comment)

    def claude_calls(self, text):
        runner = FakeRunner(self.routes(text))
        self.assertEqual(self.run_worker(runner), 0)
        return [a for a, _, _ in runner.calls if "stream-json" in " ".join(a)]

    def test_declared_edit_dirs_go_to_add_dir_and_end_with_a_separator(self):  # AC1
        for edits, dirs in ((["/tmp/kagari-x/marker.txt"], ["/tmp/kagari-x"]),
                            (["/tmp/kagari-x/a.txt", "/tmp/kagari-x/b.txt", "/tmp/kagari-y/*.txt"],
                             ["/tmp/kagari-x", "/tmp/kagari-y"])):
            with self.subTest(edits=edits):
                calls = self.claude_calls(body(*["- edit: " + e for e in edits], "- bash: ls -l"))
                self.assertEqual(len(calls), 1)
                argv = calls[0]
                at = argv.index("--add-dir")
                self.assertEqual(argv[at + 1:at + 1 + len(dirs)], dirs)
                self.assertEqual(argv[at + 1 + len(dirs)], "--")  # the variadic option cannot eat what follows
                self.assertEqual(argv.count("--add-dir"), 1)
                settings = json.loads(next(a for a in argv if a.startswith("--settings="))[len("--settings="):])
                self.assertFalse([r for r in settings["permissions"]["allow"] if "kagari-x" in r])

    def test_no_edit_declaration_means_no_add_dir_and_review_never_gets_it(self):  # AC2
        for text in (TEST_BODY % 7, body("- bash: ls -l")):
            with self.subTest(text=text[-20:]):
                self.assertNotIn("--add-dir", self.claude_calls(text)[0])
        self.assertEqual(dec.edit_dirs(body("- edit: /a/b/../c/d", "- edit: rel/x")), [])
        runner = FakeRunner({})
        worker = mvi.Worker("o/r", run=runner, log=lambda _: None)
        with tempfile.TemporaryDirectory() as tmp:
            worker.run_review(tmp, tmp, 7, ["x"], "diff", "ok", None)
        review = [a for a, _, _ in runner.calls if "stream-json" in " ".join(a)]
        self.assertEqual(len(review), 1)
        self.assertNotIn("--add-dir", review[0])

    def test_dir_is_opened_but_undeclared_sibling_is_not_allowed(self):  # AC4
        grants, _ = snapshot(body("- edit: /tmp/kagari-x/marker.txt"))
        self.assertEqual(dec.edit_dirs(body("- edit: /tmp/kagari-x/marker.txt")), ["/tmp/kagari-x"])
        self.assertEqual(led.decide(grants, "Write", {"file_path": "/tmp/kagari-x/marker.txt"}, NOW)[0], "allow")
        self.assertIsNone(led.decide(grants, "Write", {"file_path": "/tmp/kagari-x/other.txt"}, NOW)[0])

    def test_body_edited_after_approval_stops_the_run(self):  # AC4
        runner = FakeRunner(self.routes(body("- bash: ls -l"), edited_at="2026-11-14T02:00:00Z"))
        self.assertEqual(self.run_worker(runner), 0)
        self.assertEqual(runner.added_labels(), [mvi.BLOCKED])
        self.assertIn("was edited after", self.comments(runner, 7)[0])
        self.assertFalse([a for a, _, _ in runner.calls if a[0] != "gh"])

    def test_edit_before_approval_does_not_stop_but_after_approval_does(self):  # AC4
        for edited_at, stops in (("2026-11-14T00:00:00Z", False), ("2026-11-14T02:00:00Z", True)):
            with self.subTest(edited_at=edited_at):
                runner = FakeRunner(self.routes(body("- bash: ls -l"), edited_at=edited_at))
                self.assertEqual(self.run_worker(runner), 0)
                started = bool([a for a, _, _ in runner.calls if "stream-json" in " ".join(a)])
                self.assertEqual(started, not stops)
                self.assertEqual(runner.added_labels().count(mvi.BLOCKED), 1 if stops else 0)

    def test_denied_command_forms_block_before_claude(self):  # AC5
        forms = (["- bash: env curl x"], ["- bash: bash -c 'curl x'"], ["- bash: $(curl x)"],
                 ["- bash: cat <<EOF", "curl x", "EOF"], ["- bash: `curl x`"])
        for lines in forms:
            with self.subTest(lines=lines):
                self.assertTrue(dec.problems(body(*lines)))
                runner = FakeRunner(self.routes(body(*lines)))
                self.assertEqual(self.run_worker(runner), 0)
                self.assertFalse([a for a, _, _ in runner.calls if a[0] != "gh"])
                self.assertEqual(runner.added_labels(), [mvi.BLOCKED])
                self.assertIn("blocked [HUMAN_DECISION] before start", self.comments(runner, 7)[0])

    def test_notifying_and_backtick_text_is_made_quiet_in_blocked_comment(self):  # AC2
        runner = FakeRunner(self.routes(body("- edit: rel/`@bob` @carol/x")))
        self.assertEqual(self.run_worker(runner), 0)
        comment = self.comments(runner, 7)[0]
        self.assertIn("blocked [HUMAN_DECISION] before start", comment)
        self.assertNotIn("@bob", comment)
        self.assertNotIn("@carol", comment)
        self.assertIn("@\u200bbob", comment)
        self.assertIn("rel/'@\u200bbob'", comment)  # the backticks cannot break the code span
        self.assertEqual(dec.problems(body("- edit: a`b"))[0].startswith("`- edit: a'b`: "), True)

    def test_work_once_failure_of_another_issue_carries_nothing_over(self):  # AC1
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeRunner(self.routes(body("- bash: ls -l")))
            worker = mvi.Worker("o/r", run=runner, log=lambda _: None, ledger_path=os.path.join(tmp, "l.json"))
            self.assertEqual(worker.run_once(["upiscium"], tmp), 0)
            self.assertEqual(worker.declared, ["ls -l"])
            worker.denied = [{"tool": "Bash", "input": {"command": "rm SECRETMARK"}}]
            worker.used = [{"grant": "issue-7-decl-1", "tool": "Bash", "input": {"command": "ls -l"}}]
            other = issue(8, [mvi.APPROVED, mvi.IMPLEMENTED])
            runner.routes[("GET", "repos/o/r/issues?")] = [other]
            runner.routes[("GET", "repos/o/r/pulls?")] = []  # no PR: the review fails
            self.assertEqual(worker.review_once(tmp), 1)
            comment = self.comments(runner, 8)[0]
            self.assertIn("blocked", comment)
            for text in ("ls -l", "SECRETMARK", "declaration", "Declared operations"):
                self.assertNotIn(text, comment)
            self.assertEqual((worker.declared, worker.used, worker.denied), ([], [], []))

    def test_declaration_in_a_comment_is_not_read(self):  # AC5
        routes = self.routes(TEST_BODY % 7)
        routes[("GET", "repos/o/r/issues/7/comments")] = [{"body": "### 追加で許可する操作\n- bash: ls -l"}]
        runner = FakeRunner(routes)
        self.assertEqual(self.run_worker(runner), 0)
        self.assertTrue([a for a, _, _ in runner.calls if "stream-json" in " ".join(a)])  # Claude did start
        self.assertFalse([a for a, _, _ in runner.calls if a[:2] == ["gh", "api"] and "GET" in a
                          and any("/comments" in part for part in a)])  # comments are never fetched
        self.assertEqual(dec.matches(TEST_BODY % 7), [])

    def test_report_lists_declared_and_used_operations(self):  # AC6
        runner = FakeRunner(self.routes(body("- bash: ls -l")))
        self.assertEqual(self.run_worker(runner), 0)
        report = self.comments(runner, 70)[0]
        self.assertIn("allowed by this Issue's declaration", report)
        self.assertIn("`ls -l`", report)
        text = dec.report(["ls -l"], [{"grant": "issue-7-decl-1", "tool": "Bash", "input": {"command": "ls -l"}},
                                      {"grant": "g1", "tool": "Bash", "input": {"command": "make"}}])
        self.assertIn("actually used", text)
        self.assertEqual(text.count("`ls -l`"), 2)
        self.assertNotIn("make", text)


if __name__ == "__main__":
    unittest.main()
