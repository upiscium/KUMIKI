"""Tests for the approval requests KAGARI writes (HDC R2, #476), with a fake gh/git runner."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_request as rq  # noqa: E402
from kagari_mvi_testkit import FakeRunner, issue, stream  # noqa: E402
from test_kagari_mvi_run import RunOnceTest  # noqa: E402

READY = {"data": {"markPullRequestReadyForReview": {"pullRequest": {"isDraft": False}}}}
BODY = ("> **防ぐ誤り：** 依頼が手書きでぶれること。\n\n### 目的\nKAGARI が承認依頼を作る。\n\n"
        "### 要件\n1. Ready のとき PR にコメントする\n\n### 受入条件\n- [ ] greet() returns Hello\n"
        "- [ ] files stay small\n\n### 非目標\n- Merge の自動化\n\n"
        "### 全体ロジック\nreview-once → Ready → 依頼\n\n### 置く理由\n材料は runner が持つ\n\n"
        "### 却下した置き場所\n- 手書き：書き忘れが残る\n- 別サービス：持ち主が増える\n")
DECLARED = "tests:\n- test_greet: greet が Hello を返す (AC1)\nuntested: AC2: 変更ファイルの範囲はテストで見ない"
TEST_COMMENT = (mvi.TEST_REPORT_PREFIX + "\n- tested commit: `%s`\n- test command: `t`\n- exit code: 0\n\n```\nok\n```\n\n"
                "テストの目的（Claude の申告。合否には使わない）：\n\n```\n" + DECLARED + "\n```")
GOOD = ("AC1: PASS — greet.py:1\nAC2: PASS — diff\nTESTS: PASS — ok\nSUMMARY: greet を足し、依頼を作る\n"
        "DEVIATION: 無し")


def review(text=GOOD, head="abc123", comments=None, body=BODY):
    implemented = issue(7, [mvi.APPROVED, mvi.IMPLEMENTED])
    implemented["body"] = body
    runner = FakeRunner({
        ("GET", "repos/o/r/issues?"): [implemented], ("GET", "repos/o/r/pulls?"): [{"number": 70}],
        ("DIFF", "repos/o/r/pulls/70"): "+def greet(): ...\n",
        ("GET", "repos/o/r/pulls/70"): {"number": 70, "node_id": "n", "head": {"sha": head}, "base": {"sha": "base123", "repo": {"default_branch": "main"}}},
        ("GET", "user"): {"login": "runner"}, ("POST", "graphql"): READY,
        ("GET", "repos/o/r/issues/70/comments"): [
            {"id": 1, "user": {"login": "runner"}, "body": TEST_COMMENT % head}] + (comments or [])})
    runner.outputs["stream-json"] = stream(text)
    with tempfile.TemporaryDirectory() as workdir:
        code = mvi.Worker("o/r", run=runner, log=lambda _: None).review_once(workdir)
    posts = [c["body"] for c in runner.api_calls("POST", "repos/o/r/issues/70/comments")]
    return code, posts, runner


class ApprovalRequestTest(unittest.TestCase):
    def request(self, **kwargs):
        code, posts, runner = review(**kwargs)
        self.assertEqual(code, 0)
        return [p for p in posts if rq.request_head(p)], runner

    def test_ready_posts_the_decision_then_the_items_in_order(self):  # AC1
        found, runner = self.request()
        self.assertEqual(len(found), 1)
        text = found[0]
        self.assertIn("`abc123`", text)
        marks = ["## 決めること", "## 1. 当初の目的", "## 2. ロジックの概要", "## 3. 目的とのずれ",
                 "## 4. 関係する全体ロジック", "## 5. ここに入れる理由", "## 6. 却下した置き場所",
                 "## 7. テストの保証範囲", "## 8. 却下した場合の影響"]
        positions = [text.index(m) for m in marks]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("merge する", text.split("## 1.")[0])
        self.assertIn("merge しない", text.split("## 1.")[0])
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.REVIEWED])

    def test_items_from_the_issue_are_copied_verbatim_and_nothing_is_invented(self):  # AC2
        text = self.request()[0][0]
        for pattern, name in ((rq.LOGIC, "全体ロジック"), (rq.WHY, "置く理由"), (rq.REJECTED, "却下した置き場所"),
                              (rq.GOAL, "目的"), (rq.REQUIREMENTS, "要件")):
            self.assertIn(rq.quote(rq.copy(BODY, pattern)), text, name)
        self.assertIn("**防ぐ誤り**\n\n> 依頼が手書きでぶれること。", text)
        self.assertIn("> - 手書き：書き忘れが残る\n> - 別サービス：持ち主が増える", text)
        self.assertIn(DECLARED, text)
        bare = BODY.split("### 全体ロジック")[0]  # the placement headings are gone: 未確認, not made up
        text = self.request(body=bare)[0][0]
        self.assertIn("未確認（Issue に `### 全体ロジック` が無い）", text)
        self.assertNotIn("review-once → Ready", text)

    def test_nothing_that_passed_is_written_but_a_failure_is(self):  # AC3
        text = self.request()[0][0]
        for word in ("PASS", "passed", "CI", "exit code", "件数", "行数", "all green"):
            self.assertNotIn(word, text)
        self.assertNotIn("確認できていないこと", text)
        outcome = {"verdicts": [("PASS", "x"), ("FAIL", "no test")], "tests": ("UNKNOWN", "none"),
                   "errored": False, "text": GOOD}
        bad = rq.approval_request(70, 7, "abc123", BODY, outcome, TEST_COMMENT % "other", False)
        self.assertIn("AC2 の判定は **FAIL**", bad)
        self.assertIn("TESTS は **UNKNOWN**", bad)
        self.assertIn("テスト結果が無い", bad)
        code, posts, _ = review(text=GOOD.replace("AC2: PASS", "AC2: FAIL"))  # Draft: no request
        self.assertFalse([p for p in posts if rq.request_head(p)])

    def test_reviewer_judgment_is_labelled_and_missing_is_unconfirmed(self):  # AC4
        text = self.request()[0][0]
        self.assertIn("レビュアーの判断（独立レビューの `SUMMARY:` 行。正本ではない）", text)
        self.assertIn("> greet を足し、依頼を作る", text)
        self.assertIn("レビュアーの判断（独立レビューの `DEVIATION:` 行。正本ではない）", text)
        self.assertIn("> 無し", text)
        text = self.request(text=GOOD.split("\nSUMMARY")[0])[0][0]
        self.assertIn("未確認（レビュアーが `SUMMARY:` を出さなかった）", text)
        self.assertIn("未確認（レビュアーが `DEVIATION:` を出さなかった）", text)
        self.assertIsNone(rq.note("SUMMARY: a\nSUMMARY: b", "SUMMARY"))
        self.assertIsNone(rq.note("SUMMARY:   ", "SUMMARY"))

    def test_a_failed_request_post_does_not_block_a_reviewed_ready_pr(self):  # review finding on #579
        boom = mock.patch.object(rq.RequestSteps, "post_approval_request", side_effect=mvi.CommandError(["gh"], 1, "boom"))
        with boom:
            code, posts, runner = review()
        self.assertEqual(code, 0)
        self.assertFalse([p for p in posts if rq.request_head(p)])  # no request was posted ...
        self.assertEqual(runner.added_labels(), [mvi.RUNNING, mvi.REVIEWED])  # ... and the review still ends reviewed
        self.assertNotIn(mvi.BLOCKED, runner.added_labels())

    def test_a_mention_copied_from_the_issue_does_not_notify(self):  # review finding on #579
        text = self.request(body=BODY.replace("review-once → Ready → 依頼", "review-once → @bob に聞く"))[0][0]
        self.assertIn("@​bob", text)
        self.assertNotIn("@bob", text)

    def test_an_old_head_request_is_marked_stale_and_never_reused(self):  # AC7
        old = {"id": 5, "user": {"login": "runner"}, "body": rq.MARK % "dead99" + "\nold request"}
        forged = {"id": 6, "user": {"login": "outsider"}, "body": rq.MARK % "dead99" + "\nforged"}
        found, runner = self.request(comments=[old, forged])
        self.assertEqual([rq.request_head(p) for p in found], ["abc123"])
        patches = runner.api_calls("PATCH", "repos/o/r/issues/comments/")
        self.assertEqual(len(patches), 1)  # only the runner's own, only the old head
        self.assertIn("repos/o/r/issues/comments/5", [a[6] for a, _, _ in runner.calls if a[3] == "PATCH"][0])
        self.assertTrue(rq.is_stale(patches[0]["body"]))
        self.assertIn("新しい head への承認として使わない", patches[0]["body"])
        self.assertIn("`abc123`", patches[0]["body"])
        same = {"id": 7, "user": {"login": "runner"}, "body": rq.MARK % "abc123" + "\nalready"}
        found, runner = self.request(comments=[same])  # the same head: no second request
        self.assertEqual(found, [])
        self.assertEqual(runner.api_calls("PATCH", "repos/o/r/issues/comments/"), [])


class HumanDecisionRequestTest(RunOnceTest):
    def stop(self, status):
        runner = FakeRunner(self.routes())
        runner.outputs["stream-json"] = stream(status)
        self.assertEqual(self.run_worker(runner), 1)
        return self.comments(runner, 7)[0]

    def test_human_decision_stop_carries_where_why_impact_options_invariants(self):  # AC5
        text = self.stop("status: BLOCKED: HUMAN_DECISION: which module owns it")
        for part in ("### 決めること", "which module owns it", "### どこ", "Issue: #7", "run-once の流れ",
                     "### なぜ今", "`HUMAN_DECISION` として止まった", "### 現在の状態", "### 影響範囲",
                     "確認できたもの", "推定のもの", "### 選択肢", "作らない（選択肢が 2 つ以上は確認できなかった）",
                     "### 満たすべき不変条件", "### 未確認のこと", "### 推奨（人間の判断を置き換えない）",
                     "`kagari:approved` を付け直す"):
            self.assertIn(part, text)
        reason = "which?\n- A: in exec\n- B: in a new module\nRecommend: B"
        text = rq.decision_request(7, "claude", reason, mvi_body(), {"number": 70, "head": {"sha": "h1"}}, None)
        self.assertIn("- A: in exec\n  - 変わるもの・変わらないもの・利点・手戻り：未確認", text)
        self.assertIn("- B: in a new module", text)
        self.assertIn("`h1`", text)
        self.assertIn("B", text.split("### 推奨")[1])
        self.assertIn("> - Merge の自動化", text)

    def test_rules_ask_for_option_lines_and_a_separate_recommend_line(self):  # AC1
        import kagari_mvi_exec as ex
        for part in ("`- A: <option>`", "`- B: <option>`", "one per line", "`Recommend: <A or B and why>`",
                     "separate line"):
            self.assertIn(part, ex.AGENT_RULES)

    def test_reason_in_the_ruled_format_gives_two_options_and_a_recommendation(self):  # AC2
        reason = "Count runs of spaces?\n- A: one separator\n- B: empty words\nRecommend: A, simpler"
        self.assertEqual(rq.option_lines(reason), ["- A: one separator", "- B: empty words"])
        text = rq.decision_request(7, "claude", reason, mvi_body(), None, None)
        self.assertIn("- A: one separator", text)
        self.assertIn("- B: empty words", text)
        self.assertIn("A, simpler", text.split("### 推奨")[1])
        self.assertNotIn("作らない（選択肢が 2 つ以上は確認できなかった）", text)

    def test_one_line_reason_still_makes_no_options_and_no_recommendation(self):  # AC3
        reason = 'Should whitespace be one separator (A: "a  b" gives 2) or empty words (B: 3)? Recommend A.'
        self.assertEqual(rq.option_lines(reason), [])
        text = rq.decision_request(7, "claude", reason, mvi_body(), None, None)
        self.assertIn("作らない（選択肢が 2 つ以上は確認できなかった）", text)
        self.assertIn("推奨（エージェントの報告に無い。runner は推奨しない）", text)

    def test_unreadable_context_is_written_as_unconfirmed(self):  # AC5
        text = rq.decision_request(7, "start", "x", None, None, "CommandError")
        self.assertIn("Issue・PR を読めなかった（CommandError）", text)
        self.assertIn("現在の head", text)

    def test_technical_and_operational_stops_make_no_request(self):  # AC6
        for status in ("status: BLOCKED: tests keep failing", "status: BLOCKED: OPERATIONAL: disk full"):
            text = self.stop(status)
            self.assertNotIn("人間の判断の依頼", text, status)
            self.assertNotIn("### 決めること", text, status)


def mvi_body():
    return BODY


if __name__ == "__main__":
    unittest.main()
