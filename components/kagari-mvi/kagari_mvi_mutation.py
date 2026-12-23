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
from typing import Any, Dict, List, Optional, Tuple

import kagari_mvi_consts as consts
import kagari_mvi_mutants as mutants_mod
import kagari_mvi_secrets as secret
import kagari_mvi_slots as slots
from kagari_mvi_exec import SAFE_GIT, TEST_TIMEOUT, CommandError, new_mark
from kagari_mvi_issue import test_command
from kagari_mvi_lock import clone_held, shared_dir
from kagari_mvi_state import BLOCKED, RUNNING, TEST_REPORT_PREFIX, label_names, report_header, runner_exit_code

BRANCH = re.compile(r"kagari/issue-([1-9][0-9]*)")
PREFIX = "kagari-mvi: mutation report（参考。合否・Ready・merge には使わない）"
MINUTES_DEFAULT = 15  # no new mutant starts after this
MAX_MUTANTS = 30  # run at most this many
SLOWER = 3  # a mutant may take this many times the unchanged run (an endless loop counts as noticed)
MIN_TIMEOUT = 10  # seconds
SHOWN = 20  # survivors listed in the comment
# No .pyc: Python trusts one by the size and the second of the source, and two mutants can share both.
NO_PYC = "PYTHONDONTWRITEBYTECODE=1; export PYTHONDONTWRITEBYTECODE\n"
WRITE = 'cat > "$1"'  # as the agent user: the test may have left a link there, and the runner must not follow it


def add_parser(sub: Any) -> Any:
    parser = sub.add_parser("mutation-once", help="report how many small wrong changes of a runner PR its tests notice (ADR-0019)")
    parser.add_argument("--pr", type=int, help="this runner PR, open or merged (default: the oldest open one without a report)")
    parser.add_argument("--minutes", type=int, default=MINUTES_DEFAULT, help="start no new mutant after this (default %d)" % MINUTES_DEFAULT)
    return parser


def cell(text: str) -> str:
    """Code of the PR as one code span: no line break, no markup and no mention can come out of it."""
    return "`%s`" % (" ".join(text.split())[:120].replace("`", "'") or " ")


def report(head: str, test: str, total: int, results: List[Tuple[Any, bool]], seconds: float, why: str) -> str:
    if not results:
        why = "%s。テスト 1 回が長く、1 件も実行できなかったので、テストの良し悪しは分からない" % why
    missed = [mutant for mutant, noticed in results if not noticed]
    lines = [PREFIX, "", "- head: `%s`" % head, "- test command: %s（変えない版は %d 秒で通過）" % (cell(test), round(seconds)),
             "- テストが気づいた変異: %d / %d（変異の候補は %d 件。%s）" % (len(results) - len(missed), len(results), total, why)]
    if missed:
        lines += ["", "どのテストも気づかなかった変異（コードをこう変えても、テストは通る）：", ""]
        lines += ["- %s：%s → %s" % (cell("%s:%d" % (m.path, m.line)), cell(m.before), cell(m.after)) for m in missed[:SHOWN]]
        lines += ["- ほか %d 件" % (len(missed) - SHOWN)] if len(missed) > SHOWN else []
        lines += ["", "動きが変わらない変異（等価な変異）も混ざるので、すべてがテストの不足とは限りません。"]
    return "\n".join(lines)


class MutationSteps:
    """Host-side steps; the Worker provides api, api_pages, run, log, repo, slug and the AgentSteps."""

    def mutation_once(self, workdir: str, pr_number: Optional[int] = None, minutes: int = MINUTES_DEFAULT) -> int:
        """0: a report was posted, or there was nothing to do. 1: it could not be made (logged, nothing blocked)."""
        me = self.api("GET", "user")["login"]
        found = ([self.api("GET", self.repo_path("/pulls/%d" % pr_number)) or {}] if pr_number is not None
                 else self.api_pages(self.repo_path("/pulls?state=open")))
        pulls = [p for p in found if BRANCH.fullmatch((p.get("head") or {}).get("ref") or "")
                 and (p.get("user") or {}).get("login") == me
                 and ((p.get("head") or {}).get("repo") or {}).get("full_name") == self.repo]
        for pull in sorted(pulls, key=lambda p: p["number"]):
            number = int(BRANCH.fullmatch(pull["head"]["ref"]).group(1))
            with contextlib.ExitStack() as stack:  # Issue lock and slot, kept until the report is posted
                if slots.pick(stack, workdir, self.slug, [{"number": number, "created_at": ""}], self.log,
                              self.slots_path) is None:
                    continue
                try:
                    if self.mutation_locked(workdir, number, pull, me, minutes):
                        return 0
                except Exception as error:  # noqa: BLE001 - a report only: no label is touched
                    self.log("mutation-once: PR #%d failed: %s" % (pull["number"], getattr(error, "output", "") or error))
                    return 1
        self.log("mutation-once: no PR to report on")
        return 0

    def mutation_locked(self, workdir: str, number: int, pull: Dict[str, Any], me: str, minutes: int) -> bool:
        """True when a report was posted."""
        def skip(why: str) -> bool:
            self.log("mutation-once: PR #%d skipped: %s" % (pull["number"], why))
            return False
        head = pull["head"]["sha"]
        issue = self.api("GET", self.repo_path("/issues/%d" % number)) or {}
        if {RUNNING, BLOCKED} & set(label_names(issue)):
            return skip("Issue #%d is running or blocked" % number)
        mine = [c.get("body") or "" for c in self.api_pages(self.repo_path("/issues/%d/comments" % pull["number"]))
                if (c.get("user") or {}).get("login") == me]
        if any(body.startswith(PREFIX) and "- head: `%s`" % head in body for body in mine):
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
        found = self.mutants_of(clone, pull["base"]["sha"], head)
        if not found:
            return skip("the PR adds no Python code that can be mutated")
        results, seconds, why = self.run_mutants(workdir, clone, number, head, test, found, minutes)
        self.comment(pull["number"], report(head, test, len(found), results, seconds, why))
        self.log("mutation-once: PR #%d: %d of %d mutants noticed" % (
            pull["number"], sum(noticed for _, noticed in results), len(results)))
        return True

    def mutants_of(self, clone: str, base: str, head: str) -> List[Any]:
        git = ["git", "--literal-pathspecs", "-C", clone] + SAFE_GIT
        for sha in (base, head):
            self.run(git + ["fetch", "--no-tags", "origin", sha])
        span, found = "%s...%s" % (base, head), []
        names = self.run(git + ["diff", "--no-ext-diff", "--name-only", "--diff-filter=AMR", "-z", span]).split("\0")
        for path in sorted(filter(mutants_mod.is_target, names)):
            patch = self.run(git + ["diff", "--no-ext-diff", "--no-textconv", "-M", "-U0", span, "--", path])
            found += mutants_mod.of_file(path, self.run(git + ["show", "%s:%s" % (head, path)]), mutants_mod.changed_lines(patch))
        return found

    def run_mutants(self, workdir: str, clone: str, number: int, head: str, test: str, found: List[Any],
                    minutes: int) -> Tuple[List[Tuple[Any, bool]], float, str]:
        """([(mutant, noticed)], seconds of the unchanged run, why it ended). Raises when the unchanged run fails."""
        checkout = shared_dir(workdir, self.slug, "issue-%d.mutate" % number)
        git = ["git", "-C", clone] + SAFE_GIT
        mark = new_mark(self.slug, number, "mutate")
        os.umask(0o002)  # the agent user writes the mutants into these files
        self.remove_leftover(checkout)
        try:
            with clone_held(workdir, self.slug, number, self.log):
                self.run(git + ["worktree", "prune"])
                self.run(git + ["worktree", "add", "--detach", checkout, head])
                if os.path.lexists(os.path.join(checkout, ".git")):
                    os.remove(os.path.join(checkout, ".git"))  # as in run_test: the tests see no repository here
                self.run(git + ["worktree", "prune"])
            start = time.monotonic()
            code, output = self.timed_test(checkout, test, TEST_TIMEOUT, mark)
            seconds = time.monotonic() - start
            if code != 0:
                raise ValueError("the test fails (exit %d) on the unchanged head: %s" % (code, output.strip()[-300:]))
            limit = min(TEST_TIMEOUT, max(MIN_TIMEOUT, int(seconds * SLOWER) + 1))
            results: List[Tuple[Any, bool]] = []
            why = "すべて実行した"
            for mutant in mutants_mod.spread(found):
                if len(results) == MAX_MUTANTS:
                    why = "上限の %d 件まで実行した" % MAX_MUTANTS
                    break
                if time.monotonic() - start + seconds > minutes * 60:
                    why = "%d 分の上限まで実行した" % minutes
                    break
                self.write_as_agent(checkout, mutant.path, mutant.text)
                results.append((mutant, self.timed_test(checkout, test, limit, mark)[0] != 0))
                self.write_as_agent(checkout, mutant.path, mutant.original)
            return results, seconds, why
        finally:
            self.kill_agent_processes(mark=mark)
            self.remove_leftover(checkout)

    def timed_test(self, checkout: str, test: str, limit: int, mark: str) -> Tuple[int, str]:
        """The Issue's test command as run_test starts it; what it leaves running is stopped before the next one."""
        try:
            return 0, self.run(self.as_agent(checkout, [NO_PYC + test, str(limit)], mark, login=False),
                               timeout=limit + consts.OUTER_GRACE_SECONDS)
        except CommandError as error:
            return error.code, error.output
        finally:
            self.kill_agent_processes(mark=mark)

    def write_as_agent(self, checkout: str, path: str, text: str) -> None:
        self.run(["sudo", "-n", "-u", self.agent_user, "-H", "--", "sh", "-c", WRITE, "sh", os.path.join(checkout, path)],
                 input=text)
