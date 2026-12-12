"""Tests for the protected files an Issue declared (#638): snapshot list, hook decision, old snapshots."""
import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_ledger as led  # noqa: E402
from kagari_mvi_testkit import TEST_BODY, FakeRunner  # noqa: E402

NOW = datetime.datetime(2026, 12, 12, 12, 0, tzinfo=datetime.timezone.utc)
WT = "/srv/wt/issue-1"
DECLARED = [WT + "/.github/workflows/x.yml", WT + "/docs/", WT + "/.claude/"]


def decide(tool, path, protected=DECLARED, grants=()):
    return led.decide(list(grants), tool, {"file_path": path}, NOW, protected)[0]


def body(*items):
    return TEST_BODY % 7 + "\n### 変更する保護ファイル\n" + "\n".join("- " + i for i in items) + "\n"


def snapshot(text, worktree=None):
    with tempfile.TemporaryDirectory() as tmp:
        worker = mvi.Worker("o/r", run=FakeRunner({}), log=lambda _: None, ledger_path=os.path.join(tmp, "l.json"))
        grants = os.path.join(tmp, "wt.grants.json")
        worker.write_grants(grants, os.path.join(tmp, "a.jsonl"), 7, text, worktree)
        return json.load(open(grants, encoding="utf-8")), tmp


class SnapshotTest(unittest.TestCase):
    def test_snapshot_lists_absolute_declared_paths_and_is_empty_without_declaration(self):  # AC1
        data, _ = snapshot(body(".github/workflows/x.yml", "`.claude/` note"), WT)
        self.assertEqual(data["protected"], [WT + "/.github/workflows/x.yml", WT + "/.claude/"])
        self.assertEqual(snapshot(TEST_BODY % 7, WT)[0]["protected"], [])

    def test_old_snapshot_without_the_list_reads_as_empty(self):  # AC6
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "g.json")
            json.dump({"grants": []}, open(path, "w"))
            self.assertEqual(led.load_protected(path), [])
            self.assertEqual(led.load(path), [])
            json.dump({"grants": [], "protected": "bad"}, open(path, "w"))
            self.assertEqual(led.load_protected(path), [])


class DecideTest(unittest.TestCase):
    def test_declared_files_are_left_to_claude(self):  # AC2
        for tool in ("Write", "Edit"):
            for path in (WT + "/.github/workflows/x.yml", WT + "/.claude/settings.json", WT + "/.claude/a/b.md"):
                self.assertIsNone(decide(tool, path), (tool, path))

    def test_undeclared_protected_files_stay_denied(self):  # AC3
        for path in (WT + "/CLAUDE.md", WT + "/.github/workflows/other.yml", WT + "/sub/AGENTS.md"):
            self.assertEqual(decide("Write", path), "deny", path)
        self.assertEqual(decide("Edit", WT + "/.github/workflows/x.yml.bak"), "deny")
        self.assertEqual(decide("Write", WT + "/CLAUDE.md", [WT + "/.github/workflows/x.yml"]), "deny")

    def test_without_declaration_every_protected_file_is_denied(self):  # AC4
        for path in (WT + "/.github/workflows/x.yml", WT + "/CLAUDE.md", WT + "/.claude/settings.json"):
            self.assertEqual(decide("Write", path, []), "deny", path)
            self.assertEqual(led.decide([], "Write", {"file_path": path}, NOW)[0], "deny")

    def test_dotdot_path_never_matches_the_list(self):  # AC5
        self.assertEqual(decide("Write", WT + "/.github/workflows/../../CLAUDE.md"), "deny")
        self.assertEqual(decide("Write", WT + "/.claude/../CLAUDE.md"), "deny")

    def test_declared_file_still_goes_on_to_grants_and_other_rules_do_not_change(self):  # AC7
        grant = {"id": "g", "kind": "edit", "match": WT + "/.github/workflows/x.yml", "scope": "host",
                 "expires": "2027-01-01T00:00:00Z", "revoked": None}
        self.assertEqual(decide("Write", WT + "/.github/workflows/x.yml", grants=[grant]), "allow")
        self.assertEqual(led.decide([], "Bash", {"command": "curl x"}, NOW, DECLARED)[0], "deny")
        self.assertIsNone(led.decide([], "Bash", {"command": "ls"}, NOW, DECLARED)[0])

    def test_hook_output_shape_and_reading_the_snapshot(self):  # AC7
        with tempfile.TemporaryDirectory() as tmp:
            grants, audit = os.path.join(tmp, "g.json"), os.path.join(tmp, "a")
            json.dump({"grants": [], "protected": DECLARED}, open(grants, "w"))
            event = lambda p: json.dumps({"tool_name": "Write", "tool_input": {"file_path": p}})  # noqa: E731
            self.assertEqual(led.hook(grants, audit, event(WT + "/.claude/s.json"), NOW), ("", 0))
            out, code = led.hook(grants, audit, event(WT + "/CLAUDE.md"), NOW)
            self.assertEqual(code, 0)
            self.assertEqual(set(json.loads(out)["hookSpecificOutput"]),
                             {"hookEventName", "permissionDecision", "permissionDecisionReason"})
            self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
