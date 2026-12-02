"""Tests for `orientation-once` (#477): read-only, one set of facts, an allow-listed snapshot."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_orientation as ori  # noqa: E402
from kagari_mvi_testkit import FakeRunner, issue  # noqa: E402

NOW = lambda: "2026-12-01T00:00:00Z"  # noqa: E731
BLOCK = "kagari-mvi: blocked [HUMAN_DECISION] at stage `x`.\n\nSECRET-BODY /home/x/key"


def routes(extra=None, blocked_comment=BLOCK):
    pull = lambda n, **kw: dict({"number": n, "state": "open", "draft": True, "merged_at": None,  # noqa: E731
                                 "head": {"ref": "kagari/issue-%d" % n}}, **kw)
    table = {
        ("GET", "repos/o/r/issues?"): [
            issue(1, [mvi.APPROVED]), issue(2, [mvi.APPROVED, mvi.RUNNING, mvi.BLOCKED]),
            issue(3, [mvi.APPROVED, mvi.IMPLEMENTED, mvi.REVIEWED]), issue(4, ["bug"]),
            issue(5, [mvi.IMPLEMENTED], pr=True)],
        ("GET", "repos/o/r/pulls?"): [pull(3), pull(6, state="closed", merged_at="2026-11-25T00:00:00Z", closed_at="2026-11-25T00:00:00Z",
                                                     draft=False),
                                      {"number": 9, "head": {"ref": "other"}, "state": "open"}],
        ("GET", "repos/o/r/tags"): [{"name": "v0.1.0", "commit": {"sha": "abc"}}],
        ("GET", "repos/o/r/commits/abc"): {"commit": {"committer": {"date": "2026-01-01T00:00:00Z"}}},
        ("GET", "repos/o/r/issues/2/comments"): [{"body": "hello"}, {"body": blocked_comment}],
        ("GET", "repos/o/r/issues/473"): {"title": "Epic", "body": "### 子 Issue\n- [x] a\n- [ ] b\n- [ ] c\n"},
    }
    table.update(extra or {})
    return table


def run(table, out, plan=(), fail=None):
    runner = FakeRunner(table, fail=fail)
    worker = mvi.Worker("o/r", run=runner, log=lambda m: None)
    code = ori.orientation_once(worker, out, plan, now=NOW)
    return code, runner


def snap(out):
    with open(os.path.join(out, "orientation-o__r.json"), encoding="utf-8") as handle:
        return json.load(handle)


class OrientationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "o")
        self.addCleanup(self.tmp.cleanup)

    def test_snapshot_contract_and_report_agree(self):  # AC1, AC2
        code, _ = run(routes(), self.out, [473])
        self.assertEqual(code, 0)
        data = snap(self.out)
        self.assertEqual(data["schema"], "kagari.mvi.orientation/v2")
        self.assertEqual(data["produced_at"], "2026-12-01T00:00:00Z")
        self.assertEqual(data["observation"], {"status": "ok", "error_code": None})
        self.assertEqual([(i["number"], i["state"], i["blocked_kind"]) for i in data["issues"]],
                         [(1, "approved", None), (2, "blocked", "HUMAN_DECISION"), (3, "reviewed", None)])
        self.assertEqual([(p["number"], p["state"]) for p in data["prs"]["recent"]], [(3, "draft"), (6, "merged")])
        self.assertEqual(data["prs"]["omitted"], 0)
        self.assertEqual(data["plan"], {"status": "KNOWN", "sources": [473], "done": 1, "total": 3})
        self.assertEqual(data["tags"], ["v0.1.0"])
        with open(os.path.join(self.out, "orientation-o__r.md"), encoding="utf-8") as handle:
            report = handle.read()
        self.assertIn("1 of 3 checklist items done", report)
        self.assertIn("[#2](https://github.com/o/r/issues/2) [HUMAN_DECISION]", report)
        self.assertIn("- blocked: 1", report)
        self.assertIn("#6 merged", report)
        self.assertLessEqual(os.path.getsize(os.path.join(self.out, "orientation-o__r.json")), 256 * 1024)

    def test_no_forbidden_content_and_unknown_input_keys_not_projected(self):  # AC2
        extra = {("GET", "repos/o/r/tags"): [{"name": "v1", "path": "/srv/x", "token": "ghp_SECRET",
                                              "commit": {"sha": "abc"}}]}
        table = routes(extra)
        table[("GET", "repos/o/r/issues?")][0]["session_id"] = "SESS-123"
        table[("GET", "repos/o/r/issues?")][0]["new_field"] = "NEWFIELD"
        run(table, self.out, [473])
        text = json.dumps(snap(self.out)) + open(os.path.join(self.out, "orientation-o__r.md")).read()
        for word in ("SECRET", "/home/", "/srv/x", "SESS-123", "NEWFIELD", "ghp_", "hello"):
            self.assertNotIn(word, text)
        data = snap(self.out)
        self.assertEqual(set(data["issues"][0]), {"number", "state", "blocked_kind"})
        self.assertEqual(set(data), {"schema", "produced_at", "observation", "repo", "plan", "issues",
                                     "prs", "tags", "changes", "next"})
        self.assertIsNone(ori.blocked_kind([{"body": "kagari-mvi: blocked [EVIL]"}]))

    def test_project_ignores_added_fact_keys(self):  # AC2
        facts = {"repo": "o/r", "plan": {"status": "UNKNOWN", "sources": [], "title": None, "done": None,
                                          "total": None, "extra": 1},
                 "issues": [{"number": 1, "state": "approved", "blocked_kind": None, "body": "B"}],
                 "prs": {"recent": [], "omitted": 0}, "tags": [], "changes": None, "next": [], "secret": "S"}
        self.assertNotIn("S", json.dumps(ori.project(facts, "t")).replace('"o/r"', ""))
        self.assertNotIn("body", ori.project(facts, "t")["issues"][0])

    def test_unknown_plan_is_unknown_not_invented(self):  # AC6
        run(routes(), self.out)
        data = snap(self.out)
        self.assertEqual(data["plan"], {"status": "UNKNOWN", "sources": [], "done": None, "total": None})
        with open(os.path.join(self.out, "orientation-o__r.md"), encoding="utf-8") as handle:
            report = handle.read()
        self.assertIn("UNKNOWN (no explicit plan source)", report)
        self.assertIn("plan items left: UNKNOWN", report)
        empty = {("GET", "repos/o/r/issues/473"): {"title": "E", "body": "### 子 Issue\nno checklist"}}
        run(routes(empty), self.out, [473])
        self.assertEqual(snap(self.out)["plan"]["status"], "UNKNOWN")

    def test_plan_counts_only_the_child_issue_checklist(self):  # AC1
        body = ("intro\n- [x] outside before\n### 子 Issue\n- [x] #474\n- [ ] #475\n- [x] #476\n\n"
                "### 受入条件\n- [ ] ac1\n- [ ] ac2\n- [x] ac3\n")
        run(routes({("GET", "repos/o/r/issues/473"): {"title": "E", "body": body}}), self.out, [473])
        self.assertEqual(snap(self.out)["plan"], {"status": "KNOWN", "sources": [473], "done": 2, "total": 3})

    def test_plan_without_child_heading_is_unknown(self):  # AC2
        body = "## 子 Issue\n- [x] a\n### 受入条件\n- [x] ac1\n- [ ] ac2\n"
        run(routes({("GET", "repos/o/r/issues/473"): {"title": "E", "body": body}}), self.out, [473])
        self.assertEqual(snap(self.out)["plan"], {"status": "UNKNOWN", "sources": [], "done": None, "total": None})

    def test_tags_newest_five_by_commit_date_or_unknown(self):  # AC3
        names = ["v%d" % i for i in range(7)]
        dates = {"v0": "2026-03-01", "v1": "2026-01-01", "v2": "2026-07-01", "v3": "2026-02-01",
                 "v4": "2026-06-01", "v5": "2026-05-01", "v6": "2026-04-01"}
        extra = {("GET", "repos/o/r/tags"): [{"name": n, "commit": {"sha": n}} for n in names]}
        for n in names:
            extra[("GET", "repos/o/r/commits/%s" % n)] = {"commit": {"committer": {"date": dates[n] + "T00:00:00Z"}}}
        run(routes(extra), self.out)
        self.assertEqual(snap(self.out)["tags"], ["v2", "v4", "v5", "v6", "v0"])
        with open(os.path.join(self.out, "orientation-o__r.md"), encoding="utf-8") as handle:
            self.assertIn("tags (newest first): v2, v4, v5, v6, v0", handle.read())
        code, _ = run(routes(extra), self.out, fail={"commits/v3": "boom"})
        self.assertEqual((code, snap(self.out)["tags"]), (0, None))
        with open(os.path.join(self.out, "orientation-o__r.md"), encoding="utf-8") as handle:
            self.assertIn("tags (newest first): UNKNOWN", handle.read())

    def test_prs_only_open_and_recent_others_counted(self):  # AC4
        def pull(n, **kw):
            return dict({"number": n, "state": "open", "draft": False, "merged_at": None, "closed_at": None,
                         "head": {"ref": "kagari/issue-%d" % n}}, **kw)
        pulls = [pull(1), pull(2, state="closed", merged_at="2026-11-10T00:00:00Z", closed_at="2026-11-10T00:00:00Z"),
                 pull(3, state="closed", merged_at="2026-10-01T00:00:00Z", closed_at="2026-10-01T00:00:00Z"),
                 pull(4, state="closed", closed_at="2026-10-02T00:00:00Z"),
                 pull(5, state="closed", closed_at="2026-11-30T00:00:00Z"),
                 pull(6, created_at="2025-01-01T00:00:00Z")]
        run(routes({("GET", "repos/o/r/pulls?"): pulls}), self.out)
        data = snap(self.out)["prs"]
        self.assertEqual([(p["number"], p["state"]) for p in data["recent"]],
                         [(1, "ready"), (2, "merged"), (5, "closed"), (6, "ready")])
        self.assertEqual(data["omitted"], 2)
        self.assertEqual(set(snap(self.out)["prs"]), {"recent", "omitted"})
        with open(os.path.join(self.out, "orientation-o__r.md"), encoding="utf-8") as handle:
            report = handle.read()
        self.assertIn("older PRs not listed: 2", report)
        self.assertNotIn("#3 ", report)

    def test_read_only_and_independent_of_blocked(self):  # AC5
        code, runner = run(routes(), self.out, [473])
        self.assertEqual(code, 0)  # a blocked Issue exists
        self.assertTrue(runner.calls)
        self.assertTrue(all(args[3] == "GET" for args, _, _ in runner.calls))
        self.assertEqual(runner.added_labels() + runner.removed_labels(), [])

    def test_cli_entry_runs_without_other_commands(self):  # AC5
        with mock.patch.object(mvi.Worker, "__init__", lambda s, repo, **kw: None), \
                mock.patch.object(ori, "orientation_once", return_value=0) as called:
            self.assertEqual(mvi.main(["orientation-once", "--repo", "o/r", "--out-dir", self.out,
                                       "--plan-issue", "473"]), 0)
        self.assertEqual(called.call_args[0][1:], (self.out, [473]))

    def test_failure_writes_error_and_not_old_content(self):  # AC4
        run(routes(), self.out, [473])
        self.assertEqual(snap(self.out)["observation"]["status"], "ok")
        code, _ = run(routes(), self.out, [473], fail={"pulls?": "boom SECRET"})
        self.assertEqual(code, 1)
        data = snap(self.out)
        self.assertEqual(data["observation"], {"status": "error", "error_code": "github_api_failed"})
        self.assertIsNone(data["issues"])
        self.assertNotIn("SECRET", json.dumps(data))
        bad = routes({("GET", "repos/o/r/issues?"): [{"labels": [{"name": mvi.BLOCKED}]}]})
        self.assertEqual(run(bad, self.out)[0], 1)
        self.assertEqual(snap(self.out)["observation"]["error_code"], "invalid_response")

    def test_changes_since_previous_snapshot(self):  # AC1
        run(routes(), self.out)
        self.assertIsNone(snap(self.out)["changes"])
        later = routes({("GET", "repos/o/r/issues?"): [issue(1, [mvi.APPROVED, mvi.RUNNING]),
                                                       issue(3, [mvi.APPROVED, mvi.IMPLEMENTED, mvi.REVIEWED])]})
        run(later, self.out)
        self.assertEqual(snap(self.out)["changes"], [{"number": 1, "from": "approved", "to": "running"},
                                                      {"number": 2, "from": "blocked", "to": None}])
        run(routes(), self.out, fail={"tags": "x"})  # error snapshot is not a baseline
        run(routes(), self.out)
        self.assertIsNone(snap(self.out)["changes"])

    def test_too_large_is_an_error(self):  # AC2
        with mock.patch.object(ori, "MAX_BYTES", 100):
            code, _ = run(routes(), self.out)
        self.assertEqual(code, 1)
        self.assertEqual(snap(self.out)["observation"]["error_code"], "too_large")
        self.assertEqual(ori.MAX_BYTES, 256 * 1024)

    def test_interrupted_write_leaves_old_file_intact(self):  # AC3
        run(routes(), self.out, [473])
        before = open(os.path.join(self.out, "orientation-o__r.json")).read()
        with mock.patch("os.replace", side_effect=OSError("killed")):
            code, _ = run(routes(), self.out, [473])
        self.assertEqual(code, 1)
        self.assertEqual(open(os.path.join(self.out, "orientation-o__r.json")).read(), before)
        self.assertEqual([n for n in os.listdir(self.out) if n.startswith(".tmp-")], [])
        self.assertEqual(os.stat(os.path.join(self.out, "orientation-o__r.json")).st_mode & 0o077, 0)


if __name__ == "__main__":
    unittest.main()
