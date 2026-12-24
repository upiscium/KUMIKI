"""`mutation-once` (ADR-0019): how many small wrong changes of a runner PR its tests notice. A report only.

For one runner PR whose test passed: the Issue's test command runs once on the PR head as it is, then once per
mutant (kagari_mvi_mutants.py) of the Python lines the PR added, as the agent user in a checkout of its own, like
the runner's own test. One comment on the PR gives the count and the mutants that no test noticed. It decides
nothing: no label, no Ready, no merge and no other entry point reads it. It is not in the timer's service. Kept
apart from kagari_mvi_exec.py because it is its own entry point.
"""
from __future__ import annotations

import contextlib
import os
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import kagari_mvi_consts as consts
import kagari_mvi_mutants as mutants_mod
import kagari_mvi_secrets as secret
import kagari_mvi_slots as slots
from kagari_mvi_exec import SAFE_GIT, TEST_TIMEOUT, CommandError, new_mark
from kagari_mvi_issue import test_command
from kagari_mvi_lock import clone_held, shared_dir
from kagari_mvi_state import BLOCKED, RUNNING, TEST_REPORT_PREFIX, label_names, report_header, runner_exit_code

Result = Tuple[mutants_mod.Mutant, str, bool]  # the mutant, the code it replaced, whether the test noticed it
BRANCH = re.compile(r"kagari/issue-([1-9][0-9]*)")
PREFIX = "kagari-mvi: mutation report（参考。合否・Ready・merge には使わない）"
MINUTES_DEFAULT = 15  # no new mutant starts after this
MAX_MUTANTS = 30  # run at most this many
SLOWER = 3  # a mutant may take this many times the unchanged run (an endless loop counts as noticed)
MIN_TIMEOUT = 10  # seconds, also for a very short test
SHOWN = 20  # survivors listed in the comment
QUIET = "exec >/dev/null 2>&1\n"  # only the exit code counts; the output of wrong code may be anything
WRITE = 'cat > "$1"'  # as the agent user: the test may have left a link there, and the runner must not follow it


def add_parser(sub: Any) -> Any:
    parser = sub.add_parser("mutation-once", help="report how many small wrong changes of a runner PR its tests notice (ADR-0019)")
    parser.add_argument("--pr", type=int, help="this runner PR, open or merged, also when it has a report (default: the oldest open one without a report)")
    parser.add_argument("--minutes", type=int, default=MINUTES_DEFAULT, help="start no new mutant after this (default %d)" % MINUTES_DEFAULT)
    return parser


def cell(text: str) -> str:
    """Code of the PR as one code span: no line break, no markup and no mention can come out of it."""
    return "`%s`" % (" ".join(text.split())[:120].replace("`", "'") or " ")


def report(head: str, test: str, total: int, results: List[Result], seconds: float, why: str, unread: Sequence[str]) -> str:
    missed = [(mutant, before) for mutant, before, noticed in results if not noticed]
    lines = [PREFIX, "", "- head: `%s`" % head, "- test command: %s（変えない版は %d 秒で通過）" % (cell(test), round(seconds)),
             "- テストが気づいた変異: %d / %d（変異の候補は %d 件。%s）" % (len(results) - len(missed), len(results), total, why)]
    if unread:
        lines.append("- 読めず、調べていないファイル: %s" % "、".join(map(cell, unread[:SHOWN])))
    if missed:
        lines += ["", "どのテストも気づかなかった変異（コードをこう変えても、テストは通る）：", ""]
        lines += ["- %s：%s → %s" % (cell("%s:%d" % (m.path, m.line)), cell(before), cell(m.after)) for m, before in missed[:SHOWN]]
        lines += ["- ほか %d 件" % (len(missed) - SHOWN)] if len(missed) > SHOWN else []
        lines += ["", "動きが変わらない変異（等価な変異）も混ざるので、すべてがテストの不足とは限りません。"]
    return "\n".join(lines)


class MutationSteps:
    """Host-side steps; the Worker provides api, api_pages, run, log, repo, slug and the AgentSteps."""

    def mutation_once(self, workdir: str, pr_number: Optional[int] = None, minutes: int = MINUTES_DEFAULT) -> int:
        """0: a report was posted, or there was nothing to do. 1: a PR failed and no other could be reported on (logged;
        nothing is blocked)."""
        me = self.api("GET", "user")["login"]
        found = ([self.api("GET", self.repo_path("/pulls/%d" % pr_number)) or {}] if pr_number is not None
                 else self.api_pages(self.repo_path("/pulls?state=open")))
        pulls = [p for p in found if BRANCH.fullmatch((p.get("head") or {}).get("ref") or "")
                 and (p.get("user") or {}).get("login") == me
                 and ((p.get("head") or {}).get("repo") or {}).get("full_name") == self.repo]
        failed = 0
        for pull in sorted(pulls, key=lambda p: p["number"]):
            number = int(BRANCH.fullmatch(pull["head"]["ref"]).group(1))
            with contextlib.ExitStack() as stack:  # Issue lock and slot, kept until the report is posted
                if slots.pick(stack, workdir, self.slug, [{"number": number, "created_at": ""}], self.log,
                              self.slots_path) is None:
                    continue
                try:
                    if self.mutation_locked(workdir, number, pull, me, minutes, again=pr_number is not None):
                        return 0
                except Exception as error:  # noqa: BLE001 - a report only: no label is touched
                    self.log("mutation-once: PR #%d failed: %s" % (pull["number"], getattr(error, "output", "") or error))
                    failed = 1  # the next PR may still work
        self.log("mutation-once: no report was made")
        return failed

    def mutation_locked(self, workdir: str, number: int, pull: Dict[str, Any], me: str, minutes: int, again: bool) -> bool:
        """True when a report was posted. `again`: also when this head has one, e.g. to try more mutants."""
        def skip(why: str) -> bool:
            self.log("mutation-once: PR #%d skipped: %s" % (pull["number"], why))
            return False
        head = pull["head"]["sha"]
        issue = self.api("GET", self.repo_path("/issues/%d" % number)) or {}
        if {RUNNING, BLOCKED} & set(label_names(issue)):
            return skip("Issue #%d is running or blocked" % number)
        mine = [c.get("body") or "" for c in self.api_pages(self.repo_path("/issues/%d/comments" % pull["number"]))
                if (c.get("user") or {}).get("login") == me]
        if not again and any(body.startswith(PREFIX) and "- head: `%s`" % head in body for body in mine):
            return skip("head %s already has a report" % head)
        tests = [body for body in mine if body.startswith(TEST_REPORT_PREFIX)]
        if not tests or ("tested commit: `%s`" % head) not in report_header(tests[-1]) or runner_exit_code(tests[-1]) != 0:
            return skip("no passing runner test result of head %s" % head)
        test = test_command(issue.get("body"))
        if test is None:
            return skip("Issue #%d has no test command" % number)
        if secret.HEADING.search(issue.get("body") or ""):  # wrong code must not get values that work somewhere
            return skip("Issue #%d declares secrets" % number)
        clone = os.path.join(workdir, "repos", self.slug)
        deadline = time.monotonic() + minutes * 60
        found, unread = self.mutants_of(clone, pull["base"]["sha"], head)
        if not found:
            return skip("no mutant for the Python lines of the PR (%d files could not be read)" % len(unread))
        results, seconds, why = self.run_mutants(workdir, clone, number, head, test, found, deadline, minutes)
        if not results:  # a report of 0 mutants says nothing, and would keep this head from a real one
            return skip("no mutant was run: one run of its test takes %d s, so --minutes %d is too short" % (round(seconds), minutes))
        self.comment(pull["number"], report(head, test, len(found), results, seconds, why, unread))
        self.log("mutation-once: PR #%d: %d of %d mutants noticed" % (
            pull["number"], sum(noticed for _, _, noticed in results), len(results)))
        return True

    def mutants_of(self, clone: str, base: str, head: str) -> Tuple[List[Any], List[str]]:
        """(the mutants of the PR, the changed Python files that could not be read)."""
        git = ["git", "--literal-pathspecs", "-C", clone] + SAFE_GIT
        for sha in (base, head):
            self.run(git + ["fetch", "--no-tags", "origin", sha])
        span, found, unread = "%s...%s" % (base, head), [], []  # type: Tuple[str, List[Any], List[str]]
        fields = self.run(git + ["diff", "--no-ext-diff", "--name-status", "--diff-filter=AMR", "-z", "-M", span]).split("\0")
        while len(fields) > 1:
            paths = fields[1:3 if fields[0].startswith("R") else 2]  # a rename has the old path first
            fields = fields[len(paths) + 1:]
            if not mutants_mod.is_target(paths[-1]):
                continue
            blob = "%s:%s" % (head, paths[-1])
            try:
                patch = self.run(git + ["diff", "--no-ext-diff", "--no-textconv", "-M", "-U0", span, "--"] + paths)
                text = self.run(git + ["show", blob])
                exact = len(text.encode()) == int(self.run(git + ["cat-file", "-s", blob]))  # CRLF is read as LF
                mutants = mutants_mod.of_file(paths[-1], text, mutants_mod.changed_lines(patch)) if exact else None
            except UnicodeDecodeError:
                mutants = None
            if mutants is None:
                unread.append(paths[-1])
            found += mutants or []
        return found, unread

    def run_mutants(self, workdir: str, clone: str, number: int, head: str, test: str, found: List[Any],
                    deadline: float, minutes: int) -> Tuple[List[Result], float, str]:
        """(the results, seconds of the unchanged run, why it ended). Raises when the unchanged head fails before or
        after the mutants: then what the tests left behind, not the mutants, may have made them fail."""
        checkout = shared_dir(workdir, self.slug, "issue-%d.mutate" % number)
        mark = new_mark(self.slug, number, "mutate")
        os.umask(0o002)  # the agent user writes the mutants into these files

        def noticed(mutant: Any, text: str, limit: int) -> bool:
            """One run in a new checkout: nothing that an earlier run wrote there can reach this one."""
            self.new_checkout(workdir, clone, number, checkout, head)
            if mutant is not None:
                self.run(["sudo", "-n", "-u", self.agent_user, "-H", "--", "sh", "-c", WRITE, "sh",
                          os.path.join(checkout, mutant.path)], input=text)
            try:
                self.run(self.as_agent(checkout, [QUIET + test, str(limit)], mark, login=False),
                         timeout=limit + consts.OUTER_GRACE_SECONDS)
                return False
            except CommandError:
                return True
            finally:
                self.kill_agent_processes(mark=mark)

        try:
            start = time.monotonic()
            if noticed(None, "", TEST_TIMEOUT):
                raise ValueError("the test fails on the unchanged head")
            seconds = time.monotonic() - start
            limit = min(TEST_TIMEOUT, max(MIN_TIMEOUT, int(seconds * SLOWER) + 1))
            results: List[Result] = []
            why = "すべて実行した"
            for mutant in mutants_mod.spread(found):
                if len(results) == MAX_MUTANTS:
                    why = "上限の %d 件まで実行した" % MAX_MUTANTS
                    break
                if time.monotonic() + 2 * seconds > deadline:  # this one, and the unchanged head once more
                    why = "%d 分の上限まで実行した" % minutes
                    break
                made = mutants_mod.built(mutant)
                if made is not None:
                    results.append((mutant, made[0], noticed(mutant, made[1], limit)))
            if results and noticed(None, "", limit):
                raise ValueError("the test fails on the unchanged head after the mutants, so the count means nothing")
            return results, seconds, why
        finally:
            self.remove_leftover(checkout)

    def new_checkout(self, workdir: str, clone: str, number: int, checkout: str, head: str) -> None:
        git = ["git", "-C", clone] + SAFE_GIT
        self.remove_leftover(checkout)
        with clone_held(workdir, self.slug, number, self.log):
            self.run(git + ["worktree", "prune"])
            self.run(git + ["worktree", "add", "--detach", checkout, head])
            if os.path.lexists(os.path.join(checkout, ".git")):
                os.remove(os.path.join(checkout, ".git"))  # as in run_test: the tests see no repository here
            self.run(git + ["worktree", "prune"])
