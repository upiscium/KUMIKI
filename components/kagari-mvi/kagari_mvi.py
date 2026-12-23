#!/usr/bin/env python3
"""KAGARI MVI worker (ADR-0007 I-1/I-2): Issue labels -> Claude Code -> Draft PR.

State lives only in GitHub Issue labels (ADR-0007 D2). One run handles at most
one Issue. Only the Issue title and body are read; comments are never read (D4).
Uses the Python standard library plus `gh api` (REST), `git`, `sudo` and `claude`.
This file holds the GitHub side; kagari_mvi_exec.py runs the agent, tests and commit.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess, sys  # noqa: E401
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from kagari_mvi_classify import classify
from kagari_mvi_cleanup import CleanupSteps
from kagari_mvi_diff import pr_diff
from kagari_mvi_exec import SAFE_GIT, AgentSteps, Blocked, CommandError, Runner, UsageLimit, subprocess_runner
from kagari_mvi_host import RUNNER, Host
from kagari_mvi_issue import (acceptance_criteria, allowed_protected, delegation, missing_placement,
                              test_command)
from kagari_mvi_batch import work_once
from kagari_mvi_limit import LimitSteps
from kagari_mvi_orphan import orphan_branch
from kagari_mvi_overlap import notify_overlap
from kagari_mvi_pi import PiSteps
from kagari_mvi_parse import tail
from kagari_mvi_push import push_branch
from kagari_mvi_report import report, review_report
from kagari_mvi_request import RequestSteps
from kagari_mvi_update_pr import UpdateSteps
import kagari_mvi_declared as decl, kagari_mvi_ledger as ledger, kagari_mvi_consts as consts, kagari_mvi_secrets as secret  # noqa: E401
import kagari_mvi_interval as interval, kagari_mvi_slots as slots, kagari_mvi_update as update, kagari_mvi_oracle as oracle, kagari_mvi_merge as merge, kagari_mvi_retry as retry, kagari_mvi_mutation as mutation  # noqa: E401
from kagari_mvi_lock import clone_held, shared_dir  # noqa: F401
import kagari_mvi_api as api, kagari_mvi_orientation as orientation, kagari_mvi_targets as targets  # noqa: E401,E402
# Moved out in #490; re-exported so that the tests and the recipes keep their names.
from kagari_mvi_state import (APPROVED, BLOCKED, EXCLUDED, IMPLEMENTED, LABELS, REVIEWED, RUNNING,  # noqa: F401
                              TEST_REPORT_PREFIX, approval_actor, check_actor, check_body_unchanged,
                              has_labels, is_candidate, is_review_candidate, label_names, last_approval,
                              oldest, ready_decision, report_header, runner_exit_code, select_issue)

PER_PAGE = 100
quote_path = lambda value: urllib.parse.quote(value, safe="")  # noqa: E731


class Worker(PiSteps, AgentSteps, CleanupSteps, LimitSteps, RequestSteps, UpdateSteps, merge.MergeSteps, mutation.MutationSteps):
    slots_path = slots.CONFIG  # the host's N (tests replace it)

    def __init__(self, repo: str, run: Runner = subprocess_runner,
                 log: Callable[[str], None] = lambda message: print(message, file=sys.stderr),
                 agent_user: str = "kagari-agent", claude: str = "claude",
                 agent_config_dir: Optional[str] = None, reviewer: str = "claude",
                 ledger_path: Optional[str] = None) -> None:
        if repo.count("/") != 1 or not all(repo.split("/")):
            raise ValueError("--repo must be OWNER/REPO: %r" % repo)
        self.repo, self.slug = repo, repo.replace("/", "__")  # paths per repository
        self.run, self.log, self.agent_user, self.claude = run, log, agent_user, claude
        self.agent_config_dir, self.reviewer = agent_config_dir, reviewer
        self.ledger_path = ledger_path  # None: kagari-runner's ~/.local/state/kagari-mvi/ledger.json (#430)
        self.denied: List[Dict[str, Any]] = []  # operations this run's agent was refused
        self.declared: List[str] = []  # commands the Issue body declared for this run (#431)
        self.used: List[Dict[str, Any]] = []  # audit records of operations allowed in this run
        self.selected: Optional[int] = None  # the Issue run_once took last (None: none)
        self.implemented: Optional[int] = None  # the Issue run_once last made `implemented` (#535)

    # --- GitHub REST via `gh api` -------------------------------------------
    def api(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Any:
        args = ["gh", "api", "--method", method, "-H", "Accept: application/vnd.github+json", path]
        stdin = None
        if body is not None:
            args += ["--input", "-"]
            stdin = json.dumps(body)
        out = self.run(args, input=stdin)
        return json.loads(out) if out.strip() else None

    def body_edited_at(self, number: int) -> Optional[str]:
        """lastEditedAt of the Issue body. REST has no edit time, so GraphQL here only (#422)."""
        owner, name = self.repo.split("/")
        out = self.run(["gh", "api", "--method", "POST", "-H", "Accept: application/vnd.github+json",
                        "graphql", "-f", "query=query($o:String!,$n:String!,$i:Int!){repository("
                        "owner:$o,name:$n){issue(number:$i){lastEditedAt}}}",
                        "-f", "o=" + owner, "-f", "n=" + name, "-F", "i=%d" % number])
        found = ((json.loads(out).get("data") or {}).get("repository") or {}).get("issue")
        if not found:
            raise ValueError("GraphQL did not return Issue #%d: %s" % (number, out.strip()))
        return found["lastEditedAt"]

    def mark_ready(self, node_id: str) -> None:
        """Draft -> Ready. REST has no such call, so GraphQL here too (#432, ADR-0010 D3)."""
        out = self.run(["gh", "api", "--method", "POST", "-H", "Accept: application/vnd.github+json",
                        "graphql", "-f", "query=mutation($id:ID!){markPullRequestReadyForReview("
                        "input:{pullRequestId:$id}){pullRequest{isDraft}}}", "-f", "id=" + node_id])
        done = ((json.loads(out).get("data") or {}).get("markPullRequestReadyForReview") or {})
        if (done.get("pullRequest") or {}).get("isDraft") is not False:
            raise ValueError("GraphQL did not mark the PR ready: %s" % out.strip())

    def api_pages(self, path: str) -> List[Dict[str, Any]]:
        """GET every page of a list endpoint (manual paging, no --paginate)."""
        items: List[Dict[str, Any]] = []
        sep, page = "&" if "?" in path else "?", 1
        while True:
            batch = self.api("GET", "%s%sper_page=%d&page=%d" % (path, sep, PER_PAGE, page))
            items.extend(batch or [])
            if not batch or len(batch) < PER_PAGE:
                return items
            page += 1

    def repo_path(self, suffix: str = "") -> str:
        return "repos/%s%s" % (self.repo, suffix)

    def add_labels(self, number: int, *names: str) -> None:
        self.api("POST", self.repo_path("/issues/%d/labels" % number), {"labels": list(names)})

    def remove_label(self, number: int, name: str) -> None:
        try:
            self.api("DELETE", self.repo_path("/issues/%d/labels/%s" % (number, quote_path(name))))
        except CommandError as error:
            if "404" not in error.output and "Label does not exist" not in error.output:
                raise

    def comment(self, number: int, body: str) -> None:
        self.api("POST", self.repo_path("/issues/%d/comments" % number), {"body": body})

    # --- commands -------------------------------------------------------------
    def ensure_labels(self) -> List[str]:
        existing = {label["name"] for label in self.api_pages(self.repo_path("/labels"))}
        created = [name for name in LABELS if name not in existing]
        for name in created:
            self.api("POST", self.repo_path("/labels"),
                     {"name": name, "color": LABELS[name][0], "description": LABELS[name][1]})
        return created

    def list_open_labeled(self, label: str) -> List[Dict[str, Any]]:
        return self.api_pages(self.repo_path(
            "/issues?state=open&labels=%s&sort=created&direction=asc" % quote_path(label)))

    def review_once(self, workdir: str, also: Optional[int] = None) -> int:
        """`also`: an Issue number to read directly (GET), since the label search lags (#535)."""
        self.denied, self.declared, self.used = [], [], []  # nothing of an earlier run_once in a failure comment
        found = self.list_open_labeled(IMPLEMENTED)
        if also is not None and all(i["number"] != also for i in found):
            found = found + [self.api("GET", self.repo_path("/issues/%d" % also))]
        with contextlib.ExitStack() as stack:  # lock kept until the Issue is done
            issue = slots.pick(stack, workdir, self.slug, list(filter(is_review_candidate, found)), self.log, self.slots_path)
            if issue is None:
                self.log("no implemented Issue to review (or all are locked)")
                return 0
            return self.review_locked(workdir, issue)

    def review_locked(self, workdir: str, issue: Dict[str, Any]) -> int:
        number = issue["number"]
        self.log("reviewing #%d" % number)
        self.add_labels(number, RUNNING)
        stage = "find-pr"
        try:
            pr = self.find_open_pr(number)
            if pr is None:
                raise Blocked("No open PR for `%s` to review." % branch_name(number))
            stage = "inputs"
            criteria = acceptance_criteria(issue.get("body"))
            if not criteria:
                raise Blocked("The Issue body has no `### 受入条件` list to review against.")
            declared = delegation(issue.get("body"))  # the body only (HDC R1)
            if declared is not None and declared["unreadable"]:
                raise Blocked("The Issue's decision sections have lines that are not one-line bullets.")
            pr = self.api("GET", self.repo_path("/pulls/%d" % pr["number"]))
            head = pr["head"]["sha"]
            diff = pr_diff(self.run, os.path.join(workdir, "repos", self.slug), pr["base"]["sha"], head)
            test_report = self.runner_test_report(pr["number"])
            fresh = ("tested commit: `%s`" % head) in report_header(test_report)
            if not fresh:  # e.g. commits were pushed after the runner's test
                test_report = ("WARNING: this runner test result is missing or for another commit "
                               "than the reviewed head %s. Do not use it as evidence.\n\n%s"
                               % (head, test_report))
            stage = "checkout"
            review_dir = self.prepare_review_dir(workdir, number, head)  # unused by TSUMGI
            stage = "review"
            outcome = self.run_review(workdir, review_dir, number, criteria, diff, test_report, declared, issue.get("body"), oracle.for_review(self.run, os.path.join(workdir, "repos", self.slug), pr))  # main's oracle (#693)
            ready, note = ready_decision(outcome, fresh, test_report)
            not_ready = None
            if ready:
                stage = "ready"
                try:
                    self.log("#%d PR is already Ready" % number) if pr.get("draft") is False else self.mark_ready(pr["node_id"])  # #604
                except (CommandError, ValueError, KeyError) as error:  # post the verdicts, then block
                    not_ready, note = error, "\n- ready for review: failed, the PR stays Draft\n"
            stage = "report"
            self.comment(pr["number"], review_report(head, criteria, outcome, fresh) + note)
            if not_ready is not None:
                stage = "ready"
                raise not_ready
            if ready:  # HDC R2 (#476): only a Ready PR needs a human's decision
                stage = "request"
                try:
                    self.post_approval_request(pr["number"], issue, head, outcome, test_report, fresh)
                except Exception as error:  # noqa: BLE001 - reviewed and Ready: a missing request must not block it
                    self.log("#%d approval request not posted: %s" % (number, error))
            stage = "labels"
            self.add_labels(number, REVIEWED)
            self.remove_label(number, RUNNING)
        except UsageLimit as limit:  # not a failure: put the Issue back (#481)
            return self.defer_for_limit(number, limit, RUNNING)
        except Exception as error:  # noqa: BLE001 - every failure must end as blocked
            self.block_after_failure(number, stage, error)
            return 1
        self.log("#%d reviewed: PR #%d" % (number, pr["number"]))
        return 0

    def runner_test_report(self, pr_number: int) -> str:
        """The runner's own latest test comment; text that others post is ignored."""
        me = self.api("GET", "user")["login"]
        comments = self.api_pages(self.repo_path("/issues/%d/comments" % pr_number))
        mine = [c["body"] for c in comments if (c.get("user") or {}).get("login") == me
                and (c.get("body") or "").startswith(TEST_REPORT_PREFIX)]
        return mine[-1] if mine else "(no runner test result was found on the PR)"

    def prepare_review_dir(self, workdir: str, number: int, head: str) -> str:
        clone = os.path.join(workdir, "repos", self.slug)
        review_dir = shared_dir(workdir, self.slug, "issue-%d.review" % number)
        self.kill_agent_processes(prefix=self.issue_prefix(number))  # nothing left over may write into the review checkout
        self.run(["git", "-C", clone] + SAFE_GIT + ["fetch", "--prune", "origin"])
        if os.path.exists(review_dir):
            self.remove_leftover(review_dir)
        self.run(["git", "-C", clone, "worktree", "prune"])
        self.run(["git", "-C", clone] + SAFE_GIT + ["worktree", "add", "--detach", review_dir, head])
        return review_dir

    def list_open_approved(self) -> List[Dict[str, Any]]:
        return self.list_open_labeled(APPROVED)

    def run_once(self, allowed: Sequence[str], workdir: str) -> int:
        self.selected = self.implemented = None
        self.declared, self.used = [], []
        with contextlib.ExitStack() as stack:  # lock kept until the Issue is done
            issue = slots.pick(stack, workdir, self.slug, list(filter(is_candidate, self.list_open_approved())), self.log, self.slots_path)
            if issue is None:
                self.log("no approved Issue to process (or all are locked)")
                return 0
            return self.run_locked(allowed, workdir, issue)

    def run_locked(self, allowed: Sequence[str], workdir: str, issue: Dict[str, Any]) -> int:
        number = self.selected = issue["number"]
        self.log("selected #%d" % number)
        # The label search lags (#535, #537): read the Issue directly before touching anything.
        if not is_candidate(self.api("GET", self.repo_path("/issues/%d" % number)) or {}):
            self.log("#%d is no longer a candidate (label search lag)" % number)
            return 0

        events = self.api_pages(self.repo_path("/issues/%d/timeline" % number))
        reason = check_actor(approval_actor(events), allowed)
        if reason is None:
            reason = check_body_unchanged(self.body_edited_at(number),
                                          last_approval(events).get("created_at"))
        test = test_command(issue.get("body"))
        if reason is None and test is None:
            reason = ("The Issue body has no test command. Add a `### テストコマンド` "
                      "heading followed by a code block whose first line is the command.")
        missing = missing_placement(issue.get("body"))
        if reason is None and missing:
            reason = ("The Issue body lacks placement sections (ADR-0011): %s. Add each as a "
                      "`###` heading with content." % ", ".join("`### %s`" % name for name in missing))
        declared = delegation(issue.get("body"))
        if reason is None and declared is not None and declared["unreadable"]:
            reason = ("The Issue's `### 決定済み事項` / `### 委任する判断` sections have lines that are not "
                      "one-line bullets: %s. Write one item per `- ` line."
                      % "; ".join("`%s`" % line[:80] for line in declared["unreadable"][:5]))
        bad = decl.problems(issue.get("body"))
        if reason is None and bad:
            reason = ("The Issue's `### 追加で許可する操作` section has lines that cannot be used: %s. "
                      "Write `- bash: <command>` lines (this Issue's run only), then approve again."
                      % "; ".join(bad[:5]))
        reason = reason or secret.problem(issue.get("body"), self.secrets_dir, self.slug)  # names, and the host's file (#437)
        if reason is not None:
            self.add_labels(number, BLOCKED)
            kind, step = classify("start", None, reason)
            self.comment(number, "kagari-mvi: blocked [%s] before start.\n\n%s\n\nNext: %s" % (kind, reason, step))
            self.log("#%d blocked: %s" % (number, reason))
            return 0

        os.umask(0o002)  # worktree files must stay writable by the shared group
        self.add_labels(number, RUNNING)
        stage = "prepare"
        try:
            stage = "find-existing-pr"
            pr = self.find_open_pr(number)
            problem = None
            if pr is not None:  # a failed runner Draft PR, approved again, is closed and redone (#707)
                problem = retry.close_for_retry(self, pr, number, events, branch_name(number))
                pr = pr if problem else None
            if pr is None:
                stage = "worktree"
                base = self.api("GET", self.repo_path())["default_branch"]
                clone, worktree = self.prepare_worktree(workdir, number, base)
                stage = "claude"
                outcome = self.run_agent(workdir, worktree, issue, test)
                stage = "commit"
                sha, protected = self.commit_changes(clone, worktree, number,
                                                     allowed_protected(issue.get("body")))
                if not sha:
                    raise Blocked("Claude made no changes (status: %s)." % outcome["status"])
                stage = "test"
                code, output = self.run_test(clone, worktree, number, test, issue.get("body"))
                stage = "push"
                push_branch(self, workdir, clone, number)
                stage = "draft-pr"
                pr = self.create_draft_pr(issue, base)
                notify_overlap(self, workdir, pr)
                stage = "report"
                self.comment(pr["number"], report(test, code, output, outcome, sha, protected)
                             + decl.report(self.declared, self.used))
                if code != 0 or not outcome["completed"]:
                    problem = ("Draft PR #%d was created, but status is `%s` and the test "
                               "exit code is %d. See the PR comment." % (
                                   pr["number"], outcome["status"], code))
            stage = "labels"
            if problem is not None:
                raise Blocked(problem)
            self.add_labels(number, IMPLEMENTED)
            self.remove_label(number, RUNNING)
        except UsageLimit as limit:  # not a failure: put the Issue back (#481)
            return self.defer_for_limit(number, limit, RUNNING)
        except Exception as error:  # noqa: BLE001 - every failure must end as blocked
            self.block_after_failure(number, stage, error)
            return 1
        self.implemented = number
        self.log("#%d implemented: %s" % (number, pr.get("html_url", pr["number"])))
        return 0

    def block_after_failure(self, number: int, stage: str, error: Exception) -> None:
        detail = error.output if isinstance(error, CommandError) else "%s: %s" % (type(error).__name__, error)
        kind, step = classify(stage, error, "" if isinstance(error, Blocked) else detail)
        if isinstance(error, Blocked):
            body = "kagari-mvi: blocked [%s] at stage `%s`.\n\n%s" % (kind, stage, error)
        else:
            body = "kagari-mvi: failed [%s] at stage `%s`.\n\n```\n%s\n```" % (
                kind, stage, tail(detail).replace("```", "'''"))
        body += ledger.denial_report(self.denied, self.repo, number)  # still one comment
        body += decl.report(self.declared, self.used)
        if kind == "HUMAN_DECISION":  # TECHNICAL / OPERATIONAL need no human decision (#476)
            body += self.decision_section(number, stage, str(error) if isinstance(error, Blocked) else detail)
        body += "\n\nNext: " + step
        self.log("#%d %s" % (number, body))
        # Add blocked before removing running: if adding fails, running stays
        # and the Issue is not picked again.
        self.add_labels(number, BLOCKED)
        try:
            self.remove_label(number, RUNNING)
        except Exception as cleanup:  # noqa: BLE001 - still post the comment
            self.log("could not remove %s: %s" % (RUNNING, cleanup))
        self.comment(number, body)

    def find_open_pr(self, number: int) -> Optional[Dict[str, Any]]:
        owner = self.repo.split("/")[0]
        head = quote_path("%s:%s" % (owner, branch_name(number)))
        pulls = self.api("GET", self.repo_path("/pulls?state=open&head=%s" % head))
        return pulls[0] if pulls else None

    def prepare_worktree(self, workdir: str, number: int, base: str) -> Tuple[str, str]:
        clone = os.path.join(workdir, "repos", self.slug)
        worktree = shared_dir(workdir, self.slug, "issue-%d" % number)
        with clone_held(workdir, self.slug, number, self.log):  # fetch..worktree add only; leftovers are the worker's
            if os.path.isdir(os.path.join(clone, ".git")):
                self.run(["git", "-C", clone] + SAFE_GIT + ["fetch", "--prune", "origin"])
            else:
                os.makedirs(os.path.dirname(clone), exist_ok=True)
                self.run(["git"] + SAFE_GIT + ["clone", "https://github.com/%s.git" % self.repo, clone])
            found = orphan_branch(self.run, clone, number, base)
            if found == "unknown":
                raise Blocked("The remote branch %s exists with commits the worker did not make; check it and "
                              "delete it by hand, then remove kagari:blocked." % branch_name(number))
            if found == "runner":
                self.run(["git", "-C", clone] + SAFE_GIT + ["push", "origin", "--delete", branch_name(number)])
                self.log("deleted the orphaned remote branch %s" % branch_name(number))
            if os.path.exists(worktree):
                self.kill_agent_processes(prefix=self.issue_prefix(number))  # a failed run may leave processes writing here
                self.remove_leftover(worktree)
            self.run(["git", "-C", clone, "worktree", "prune"])
            self.run(["git", "-C", clone] + SAFE_GIT + ["worktree", "add", "-B", branch_name(number),
                                                         worktree, "origin/%s" % base])
        return clone, worktree

    def create_draft_pr(self, issue: Dict[str, Any], base: str) -> Dict[str, Any]:
        number = issue["number"]
        body = "%s\n\n---\n\nBase branch: `%s` (the repository's default branch)\n\nCloses #%d\n" % (
            issue.get("body") or "", base, number)
        return self.api("POST", self.repo_path("/pulls"), {
            "title": issue["title"], "head": branch_name(number), "base": base,
            "body": body, "draft": True,
        })


def branch_name(number: int) -> str:
    return "kagari/issue-%d" % number


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kagari_mvi", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    labels = sub.add_parser("ensure-labels", help="create the five kagari:* labels if missing")
    labels.add_argument("--repo", required=True, help="OWNER/REPO")
    once = sub.add_parser("run-once", help="process at most one approved Issue")
    once.add_argument("--allow-actor", action="append", required=True,
                      help="login allowed to add kagari:approved (repeat or comma-separate)")
    work = sub.add_parser("work-once", help="run-once then review-once, repeated while approved Issues remain")
    work.add_argument("--allow-actor", action="append", required=True,
                      help="login allowed to add kagari:approved (repeat or comma-separate)")
    work.add_argument("--reviewer", choices=("claude", "tsumgi"), default="claude")
    work.add_argument("--max-issues", type=int, default=consts.MAX_ISSUES_DEFAULT, help="most Issues per call (default %d)" % consts.MAX_ISSUES_DEFAULT)
    review = sub.add_parser("review-once", help="review at most one implemented Issue's PR")
    review.add_argument("--reviewer", choices=("claude", "tsumgi"), default="claude")
    cleanup = sub.add_parser("cleanup-once", help="delete branches and directories of merged PRs")
    updater = sub.add_parser("update-once", help="merge the latest base into runner PRs that fell behind, test, review")
    for command in (once, work, review, cleanup, updater, sub.add_parser("merge-once", help="merge Ready runner PRs that an oracle clause allows, or ask a human (#697)"), mutation.add_parser(sub)):
        command.add_argument("--repo", required=True, help="OWNER/REPO")
        command.add_argument("--workdir", required=True, help="directory for clones and worktrees")
        command.add_argument("--agent-user", default="kagari-agent",
                             help="user that runs Claude and tests")
        command.add_argument("--claude", default="claude", help="claude executable for the agent user")
        command.add_argument("--agent-config-dir", help="CLAUDE_CONFIG_DIR for the agent (testing only)")
    orient = sub.add_parser("orientation-once", help="read-only report and snapshot of where the repository stands")
    orient.add_argument("--repo", required=True, help="OWNER/REPO")
    orient.add_argument("--out-dir", default=orientation.DEFAULT_DIR, help="where the report and snapshot go")
    orient.add_argument("--plan-issue", type=int, action="append", default=[], help="Issue whose checklist is the plan (repeat); none: UNKNOWN")
    register = sub.add_parser("register", help="add OWNER/REPO to the host's target list and create its labels")
    register.add_argument("target", metavar="OWNER/REPO")
    register.add_argument("--allow-actor", action="append", help="login allowed to approve (default: OWNER)")
    register.add_argument("--workers", type=int, help="work-once processes started at once for it (1..%d, default 1)" % consts.MAX_WORKERS); register.add_argument("--plan-issue", type=int, action="append", help="plan Issue of the row (repeat, 1-5); `plan=` in the list")  # noqa: E702
    ledger.add_parsers(sub)
    sub.add_parser("unregister", help="remove OWNER/REPO from the target list only").add_argument("target")
    sub.add_parser("api-serve", help="serve the read-only API (GET and HEAD) on the bind in %s (ADR-0014)" % api.CONFIG)
    host = [sub.add_parser(name, help=text) for name, text in (
        ("install", "create what KAGARI owns on this host (ADR-0012)"),
        ("status", "show owned things, the receipt diff and credential diagnostics"),
        ("uninstall", "remove only what the receipt lists and is unchanged"),
        ("repair", "restore what is missing without uninstall; diagnose what was changed"),
        ("reinstall", "uninstall (keeps logs, work, logins) then install; --kumiki-ref re-pins the checkout"))]
    host[0].add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    host[0].add_argument("--adopt", action="store_true", help="record existing things that match into the receipt")
    for each in (host[0], host[4]):
        each.add_argument("--kumiki-ref", help="KUMIKI revision to pin (default: the one in the receipt, else main)")
        each.add_argument("--slots", type=int, help="agents allowed at once, 1-%d (default: the receipt's, else 1)" % consts.MAX_SLOTS)
        each.add_argument("--interval", type=int, help="minutes between the end of one cycle and the next, 1-%d (default: the receipt's, else %d)" % (interval.MAX, interval.DEFAULT))
        each.add_argument("--api-bind", help="HOST:PORT of the read-only API (default: the receipt's, else %s)" % api.DEFAULT_BIND)
    host[2].add_argument("--purge", action="store_true", help="also remove users, group and /srv/kagari")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)  # reinstall: the old code reads only --kumiki-ref
    if raw[:1] == ["reinstall"] and not {"-h", "--help"} & set(raw):
        return update.reinstall_cli(raw[1:])
    args = parse_args(raw)
    try:
        if args.command in ("install", "status", "uninstall", "repair"):
            host = Host(**{key: getattr(args, key, None) for key in ("kumiki_ref", "slots", "api_bind", "interval")})
            return {"install": lambda: host.install(args.dry_run, args.adopt), "status": host.status,
                    "uninstall": lambda: host.uninstall(args.purge), "repair": host.repair}[args.command]()
        if args.command == "register":
            run = targets.runner_as_service_user()
            return targets.register(args.target, args.allow_actor, run=run, workers=args.workers, plans=args.plan_issue,
                                    ensure_labels=lambda: Worker(args.target, run=run).ensure_labels())
        if args.command == "ledger":
            if os.geteuid() == 0:  # as for register: the ledger is kagari-runner's
                return subprocess.call(["sudo", "-n", "-u", RUNNER, "-H", "--", sys.executable,
                                        os.path.abspath(__file__)] + sys.argv[1:])
            ledger.require_runner_user()
            return ledger.cli(args)
        if args.command == "api-serve": return api.serve()  # noqa: E701 - read-only, writes nothing (#611)
        if args.command == "unregister": return targets.unregister(args.target)  # noqa: E701
        if args.command == "ensure-labels":
            worker = Worker(args.repo)
            created = worker.ensure_labels()
            print("created: %s" % (", ".join(created) if created else "(none)"))
            return 0
        if args.command == "orientation-once":
            return orientation.orientation_once(Worker(args.repo), args.out_dir, args.plan_issue)
        worker = Worker(args.repo, agent_user=args.agent_user, claude=args.claude,
                        agent_config_dir=args.agent_config_dir, reviewer=getattr(args, "reviewer", "claude"))
        if args.command == "mutation-once": return worker.mutation_once(os.path.abspath(args.workdir), args.pr, args.minutes)  # noqa: E701
        if args.command in ("review-once", "cleanup-once", "update-once", "merge-once"):
            return getattr(worker, args.command.replace("-", "_"))(os.path.abspath(args.workdir))
        allowed = [name.strip() for value in args.allow_actor for name in value.split(",")
                   if name.strip()]
        if args.command == "work-once":
            return work_once(worker, allowed, os.path.abspath(args.workdir), args.max_issues)
        return worker.run_once(allowed, os.path.abspath(args.workdir))
    except CommandError as error:
        print("kagari_mvi: %s\n%s" % (error, tail(error.output)), file=sys.stderr)
        return 1
    except (ValueError, PermissionError) as error:
        print("kagari_mvi: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
