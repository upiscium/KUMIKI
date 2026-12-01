"""Approval requests that KAGARI writes itself (HDC R2, #476): ADR-0011 D2 in #462's order.

Pure text builders plus a small mixin for the two GitHub writes. Nothing here decides: the
Issue's own words are copied verbatim, the reviewer's judgment is labelled as such, and what
could not be read is written as 未確認 (never as reassurance).
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from kagari_mvi_issue import section_text
from kagari_mvi_ledger import quiet
from kagari_mvi_parse import tail
from kagari_mvi_state import runner_exit_code

MARK = "<!-- kagari-mvi:approval-request head=%s -->"
MARK_RE = re.compile(r"\A<!-- kagari-mvi:approval-request head=([0-9a-fA-F]+) -->")
STALE = "<!-- kagari-mvi:stale -->"


def names(*words: str) -> "re.Pattern[str]":
    return re.compile(r"^#{2,6}[ \t]*(?:%s)[ \t]*$" % "|".join(words), re.M | re.I)


GOAL, REQUIREMENTS = names("目的", "Purpose"), names("要件", "Requirements")
PREVENT = names("防ぐ誤り", "Error prevented")
LOGIC, WHY, REJECTED = (names("全体ロジック", "Overall logic"), names("置く理由", "Why here"),
                        names("却下した置き場所", "Rejected placements"))
DECIDED, NON_GOALS = names("決定済み事項", "Decided"), names("非目標", "Non-goals")


def unknown(what: str) -> str:
    return "未確認（%s）" % what


def copy(body: Optional[str], pattern: "re.Pattern[str]", *bold: str) -> Optional[str]:
    """The Issue's own text under a heading (or on a `**name：**` line), verbatim; None if absent."""
    text = (section_text(body, pattern) or "").strip()
    for name in bold:
        found = re.search(r"^>?[ \t]*\*\*%s[：:]\*\*[ \t]*(.+)$" % re.escape(name), body or "", re.M)
        text = text or (found.group(1).strip() if found else "")
    return text or None


def note(text: str, key: str) -> Optional[str]:
    """The reviewer's `KEY:` line; None if missing, empty or conflicting."""
    found = {v.strip() for v in re.findall(r"^[^\w\n]*%s[^\w\n]*?[:：][ \t]*(.*)$" % key, text or "",
                                           re.M | re.I)}
    return (found.pop() or None) if len(found) == 1 else None


def declared_tests(test_report: str) -> Optional[str]:
    """The implementer's `tests:` / `untested:` declaration inside the runner's test comment."""
    found = re.search(r"^テストの目的（[^\n]*\n\s*```\n(.*?)\n```", test_report or "", re.M | re.S)
    return found.group(1).strip() if found and found.group(1).strip() else None


def quote(text: str) -> str:
    """Quoted lines; an `@name` in them must not notify anyone (#476)."""
    return "\n".join("> " + quiet(line) for line in text.strip().splitlines())


def problems(outcome: Dict[str, Any], fresh: bool, test_report: str) -> List[str]:
    """Only what is not fine; a pass is never written (#462)."""
    out = ["- AC%d の判定は **%s**: %s" % (i, status, evidence)
           for i, (status, evidence) in enumerate(outcome["verdicts"], start=1) if status != "PASS"]
    if outcome["tests"][0] != "PASS":
        out.append("- 独立レビューの TESTS は **%s**: %s" % tuple(outcome["tests"]))
    if outcome.get("delegation") and outcome["delegation"][0] != "IN":
        out.append("- DELEGATION は **%s**: %s" % tuple(outcome["delegation"]))
    if outcome["errored"]:
        out.append("- 独立レビューのセッションがエラーで終わった")
    if not fresh:
        out.append("- この head の runner のテスト結果が無い（未実施または別の commit）")
    elif runner_exit_code(test_report) != 0:
        out.append("- runner のテストが失敗した（exit code %s）" % runner_exit_code(test_report))
    return out


def approval_request(pr: int, issue: int, head: str, body: Optional[str], outcome: Dict[str, Any],
                     test_report: str, fresh: bool) -> str:
    """(a) The comment on a PR that the runner made Ready: 決めること first, then #462's 8 items."""
    prevent = copy(body, PREVENT, "防ぐ誤り")
    goal = [("目的", copy(body, GOAL)), ("防ぐ誤り", prevent), ("要件", copy(body, REQUIREMENTS))]
    goal_text = "\n\n".join("**%s**\n\n%s" % (k, quote(v)) for k, v in goal if v) \
        or unknown("Issue に `### 目的`・`### 防ぐ誤り`・`### 要件` が無い")
    def reviewer(key: str, none: str) -> str:
        value = note(outcome.get("text", ""), key)
        return ("レビュアーの判断（独立レビューの `%s:` 行。正本ではない）：\n\n%s" % (key, quote(value)) if value
                else "レビュアーの判断（正本ではない）：" + unknown(none))

    verbatim = lambda pattern, name: quote(copy(body, pattern) or "") if copy(body, pattern) \
        else unknown("Issue に `### %s` が無い" % name)  # noqa: E731
    declared = declared_tests(test_report)
    tests = ("実装役の申告（`tests:` / `untested:`。runner のテスト結果のコメントから）：\n\n```\n%s\n```"
             % declared.replace("```", "'''") if declared else
             unknown("実装役の `tests:` の申告が、runner のテスト結果に無い"))
    bad = problems(outcome, fresh, test_report)
    impact = ("この PR を merge しないと、Issue が防ごうとした次の誤りが残る：\n\n%s" % quote(prevent)
              if prevent else unknown("Issue に「防ぐ誤り」が無く、影響を書けない"))
    return "\n".join([
        MARK % head, "kagari-mvi: 承認依頼（KAGARI が生成。ADR-0011 D2・#462 の項目と順序）", "",
        "- PR: #%d / Issue: #%d" % (pr, issue),
        "- レビューした head: `%s`（この head への依頼。head が動いたら、この依頼は古く、新しい head への承認に"
        "ならない）" % head,
        "- 詳細（テスト結果・独立レビューの判定）は、PR #%d の runner のコメントにある" % pr, "",
        "## 決めること", "",
        "この PR（head `%s`）を merge して、下の「全体ロジック」の位置にこのロジックを入れてよいか。" % head, "",
        "- **merge する**：Issue #%d の実装がこの head のまま入る。人間の merge（GitHub に正確な head が"
        "記録される）が承認の回答になる" % issue,
        "- **merge しない（close・修正）**：結果は「8. 却下した場合の影響」のとおり", "",
        "## 1. 当初の目的（Issue から写した）", "", goal_text, "",
        "## 2. ロジックの概要（実際の実装）", "", reviewer("SUMMARY", "レビュアーが `SUMMARY:` を出さなかった"), "",
        "## 3. 目的とのずれ", "", reviewer("DEVIATION", "レビュアーが `DEVIATION:` を出さなかった"),
        "（ずれが無いときは、レビュアーが「無し」と書く）", "",
        "## 4. 関係する全体ロジック（Issue から写した）", "", verbatim(LOGIC, "全体ロジック"), "",
        "## 5. ここに入れる理由（Issue から写した）", "", verbatim(WHY, "置く理由"), "",
        "## 6. 却下した置き場所（Issue から写した）", "", verbatim(REJECTED, "却下した置き場所"), "",
        "## 7. テストの保証範囲", "", tests] + (["", "確認できていないこと・失敗："] + bad if bad else []) + [
        "", "## 8. 却下した場合の影響", "", impact, ""])


def option_lines(reason: str) -> List[str]:
    return [m.group(0).strip() for m in re.finditer(
        r"^[ \t]*(?:[-*]|\d{1,2}[.)]|[A-Za-z][.)]|案[ \t]*\w+[：:])[ \t]+\S.*$", reason, re.M)]


def decision_request(number: int, stage: str, reason: str, body: Optional[str],
                     pr: Optional[Dict[str, Any]], context_error: Optional[str]) -> str:
    """(b) The section added to the Issue comment of a `HUMAN_DECISION` stop (#216's items)."""
    missing = ["推奨（エージェントの報告に無い。runner は推奨しない）"]
    head = ((pr or {}).get("head") or {}).get("sha")
    options = option_lines(reason)
    logic = copy(body, LOGIC)
    decided = copy(body, DECIDED)
    invariants = "\n\n".join(quote(v) for v in (decided, copy(body, NON_GOALS)) if v)
    recommend = re.search(r"^[^\w\n]*(?:recommend\w*|推奨)[^\w\n]*?[:：][ \t]*(.+)$", reason, re.M | re.I)
    if context_error:
        missing.append("Issue・PR を読めなかった（%s）" % context_error)
    if len(options) < 2:
        missing.append("選択肢（エージェントの報告から 2 つ以上は取れなかった。1 つなら作らない）")
    if not invariants:
        missing.append("満たすべき不変条件（Issue に `### 決定済み事項`・`### 非目標` が無い）")
    if not head:
        missing.append("現在の head（PR が無い、または読めなかった）")
    opts = ("\n".join("- %s\n  - 変わるもの・変わらないもの・利点・手戻り：%s" % (
        o, unknown("エージェントの報告に無い")) for o in options) if len(options) >= 2
        else "作らない（選択肢が 2 つ以上は確認できなかった）")
    rows = [
        "## 人間の判断の依頼（kagari-mvi が生成）", "",
        "### 決めること", "", quote(tail(reason).replace("\r", "") or unknown("止まった理由が空")),
        "（上はエージェント・runner の報告の原文。意味の選択を、実装の細部として黙って決めない）", "",
        "### どこ", "", "- Issue: #%d" % number,
        "- PR: %s" % ("#%d" % pr["number"] if pr else "なし、または未確認"),
        "- 全体の流れの中の位置（Issue の `### 全体ロジック`）：\n\n%s" % (
            quote(logic) if logic else unknown("Issue に `### 全体ロジック` が無い")), "",
        "### なぜ今", "", "- 止まった事実：stage `%s` で `HUMAN_DECISION` として止まった" % stage,
        "- 止まっている作業：Issue #%d の実装（`kagari:blocked`）" % number, "",
        "### 現在の状態", "", "- head: %s" % ("`%s`" % head if head else unknown("PR の head を読めなかった")),
        "- 過去の判断（Issue の `### 決定済み事項`）：\n\n%s" % (
            quote(decided) if decided else "なし（Issue に無い）"), "",
        "### 影響範囲", "", "- 確認できたもの：Issue #%d、stage `%s`、PR %s" % (
            number, stage, "#%d" % pr["number"] if pr else "なし"),
        "- 推定のもの：runner は影響を推定しない。エージェントの報告（上の原文）に書かれた影響は、推定として読む", "",
        "### 選択肢", "", opts, "",
        "### 満たすべき不変条件", "", invariants or unknown("Issue に無い"), "",
        "### 未確認のこと", ""] + ["- " + m for m in missing] + [
        "", "### 推奨（人間の判断を置き換えない）", "",
        recommend.group(1).strip() if recommend else "無し", "",
        "### 回答のしかた", "",
        "Issue 本文の `### 決定済み事項` に選択を書き、`kagari:blocked` を外して `kagari:approved` を付け直す。"
        "別の窓口は無い。"]
    return "\n\n" + "\n".join(rows)


def request_head(comment_body: str) -> Optional[str]:
    found = MARK_RE.match(comment_body or "")
    return found.group(1) if found else None


def is_stale(comment_body: str) -> bool:
    return STALE in (comment_body or "")[:400]


def stale_body(comment_body: str, new_head: str) -> str:
    return ("%s\n> **古い依頼**：この依頼の head は `%s` で、PR の head は `%s` に動いた。この依頼を、新しい head への"
            "承認として使わない。\n\n%s" % (STALE, request_head(comment_body), new_head, comment_body))


class RequestSteps:
    def post_approval_request(self, pr: int, issue: Dict[str, Any], head: str, outcome: Dict[str, Any],
                              test_report: str, fresh: bool) -> None:
        """One request per head: older requests of the runner are marked stale, never reused (#476)."""
        me = self.api("GET", "user")["login"]
        mine = [c for c in self.api_pages(self.repo_path("/issues/%d/comments" % pr))
                if (c.get("user") or {}).get("login") == me and request_head(c.get("body") or "")]
        for c in mine:
            if request_head(c["body"]) != head and not is_stale(c["body"]) and c.get("id") is not None:
                self.api("PATCH", self.repo_path("/issues/comments/%d" % c["id"]),
                         {"body": stale_body(c["body"], head)})
        if not any(request_head(c["body"]) == head and not is_stale(c["body"]) for c in mine):
            self.comment(pr, approval_request(pr, issue["number"], head, issue.get("body"), outcome,
                                              test_report, fresh))

    def decision_section(self, number: int, stage: str, reason: str) -> str:
        """The `HUMAN_DECISION` request; whatever cannot be read becomes 未確認, never an error."""
        body = pr = failure = None
        try:
            body = (self.api("GET", self.repo_path("/issues/%d" % number)) or {}).get("body")
            found = self.find_open_pr(number)
            pr = (dict(self.api("GET", self.repo_path("/pulls/%d" % found["number"])) or {},
                       number=found["number"]) if found else None)
        except Exception as error:  # noqa: BLE001 - a poor context is written as 未確認
            failure = type(error).__name__
        return decision_request(number, stage, reason, body, pr, failure)
