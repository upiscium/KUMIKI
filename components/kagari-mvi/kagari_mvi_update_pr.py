"""`update-once` (#604): bring a runner PR up to date with its base, when git can merge it by itself.

For an open PR of `kagari/issue-<N>` whose Issue is `implemented` or `reviewed` (not running, not blocked):
behind the base (compare API `behind_by` > 0, whatever `mergeable_state` says: GitHub reports `behind`
only under branch protection) -> merge the latest base (`--no-ff`, no rebase, no force push), run the Issue's
test on the merge commit, push only if it passes, then review the new head like `review-once` does.
`dirty` -> `blocked [HUMAN_DECISION]` with the conflicting files; the agent never resolves a conflict.
Commits by anyone but the runner on the branch: the branch is left alone. Kept apart from
kagari_mvi.py because it is its own entry point, run after `work-once` and before `cleanup-once`.
"""
from __future__ import annotations

import contextlib
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import kagari_mvi_slots as slots
from kagari_mvi_exec import SAFE_GIT, Blocked, CommandError
from kagari_mvi_issue import test_command
from kagari_mvi_lock import clone_held, shared_dir
from kagari_mvi_parse import tail
from kagari_mvi_push import push_branch
from kagari_mvi_state import (BLOCKED, IMPLEMENTED, REVIEWED, RUNNING, TEST_REPORT_PREFIX, has_labels,
                              label_names)

UNKNOWN_RETRIES = 3  # re-reads of a `unknown` mergeable_state, after the first read
UNKNOWN_WAIT = 2.0  # seconds between those reads
RUNNER_AUTHOR = "kagari-mvi\tkagari-mvi@localhost"  # author name and email of the runner's commits (SAFE_GIT)
PURPOSES = "テストの目的（Claude の申告"  # the line of the test comment that the declared purposes follow
CONFLICT = "The PR branch conflicts with the latest base"  # classify.py reads these two prefixes
TEST_FAILS = "最新の base を取り込むと、テストが失敗する。PR のブランチは変えていない。"
READ_ONLY_STAGES = ("find-pr", "state")  # a failure here changed nothing: log it, do not block the Issue


def conflict_files(output: Optional[str]) -> List[str]:
    """Paths of `git merge-tree --write-tree --name-only` output: the lines between the tree id and the blank."""
    lines = (output or "").split("\n")[1:]
    return [line for line in lines[:lines.index("")] if line] if "" in lines else [line for line in lines if line]


class UpdateSteps:
    """Host-side update; the Worker provides api, run, log, repo, slug, review_locked and the other steps."""

    def update_once(self, workdir: str) -> int:
        self.denied, self.declared, self.used = [], [], []
        found: Dict[int, Dict[str, Any]] = {}
        for label in (IMPLEMENTED, REVIEWED):
            found.update({i["number"]: i for i in self.list_open_labeled(label)})
        issues = [i for i in found.values() if has_labels(i, (), (RUNNING, BLOCKED))]
        failed = 0
        for issue in sorted(issues, key=lambda i: (i["created_at"], i["number"])):
            with contextlib.ExitStack() as stack:  # Issue lock and slot, kept until this Issue is done
                if slots.pick(stack, workdir, self.slug, [issue], self.log, self.slots_path) is None:
                    continue
                failed += self.update_locked(workdir, issue)
        return 1 if failed else 0

    def update_locked(self, workdir: str, issue: Dict[str, Any]) -> int:
        number, stage = issue["number"], "find-pr"
        try:
            fresh = self.api("GET", self.repo_path("/issues/%d" % number)) or {}  # the label search lags
            if not has_labels(fresh, (), (RUNNING, BLOCKED)) or not {IMPLEMENTED, REVIEWED} & set(label_names(fresh)):
                self.log("#%d is no longer a candidate for update (label search lag)" % number)
                return 0
            pr = self.find_open_pr(number)
            if pr is None:
                self.log("#%d has no open PR to update" % number)
                return 0
            stage = "state"
            pr, state = self.mergeable_state(pr["number"])
            if state == "unknown":
                self.log("#%d PR #%d: mergeable_state is still unknown; skipped this cycle" % (number, pr["number"]))
                return 0
            if state == "dirty":
                stage = "conflict"
                raise Blocked(self.conflict_text(workdir, pr))
            behind_by = self.behind_by(pr)  # clean, behind, blocked, unstable...: the commit difference decides
            if behind_by == 0:
                return 0
            stage = "update"
            return self.merge_base(workdir, fresh, pr)
        except Exception as error:  # noqa: BLE001 - after a change, every failure must end as blocked
            if stage in READ_ONLY_STAGES:
                self.log("#%d update check failed: %s" % (number, getattr(error, "output", "") or error))
                return 1
            self.block_after_failure(number, stage, error)
            return 1

    def behind_by(self, pr: Dict[str, Any]) -> int:
        """Commits of the base that the PR head lacks: `GET compare/<base>...<head sha>`. Raises on a bad answer."""
        compare = self.api("GET", self.repo_path("/compare/%s...%s" % (pr["base"]["ref"], pr["head"]["sha"])))
        count = compare.get("behind_by") if isinstance(compare, dict) else None
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise ValueError("compare returned no usable behind_by: %r" % (compare,))
        return count

    def mergeable_state(self, pr_number: int) -> Tuple[Dict[str, Any], str]:
        for attempt in range(UNKNOWN_RETRIES + 1):
            pr = self.api("GET", self.repo_path("/pulls/%d" % pr_number)) or {}
            if pr.get("mergeable_state") != "unknown":
                return pr, str(pr.get("mergeable_state"))
            if attempt < UNKNOWN_RETRIES:
                time.sleep(UNKNOWN_WAIT)
        return pr, "unknown"

    def conflict_text(self, workdir: str, pr: Dict[str, Any]) -> str:
        """The Blocked text with the conflicting paths (read only: `git merge-tree`); unknown paths are said so."""
        clone, base, branch = self.clone_of(workdir), pr["base"]["ref"], pr["head"]["ref"]
        try:
            with clone_held(workdir, self.slug, 0, self.log):
                self.run(["git", "-C", clone] + SAFE_GIT + ["fetch", "--prune", "origin"])
                try:
                    out = self.run(["git", "-C", clone] + SAFE_GIT + [
                        "merge-tree", "--write-tree", "--name-only", "--no-messages", "origin/" + base, "origin/" + branch])
                except CommandError as error:
                    if error.code != 1:
                        raise
                    out = error.output
            files: Optional[List[str]] = conflict_files(out)
        except (CommandError, Blocked, OSError) as error:
            self.log("conflicting files could not be listed: %s" % (getattr(error, "output", "") or error))
            files = None
        listed = ("\n".join("- `%s`" % path.replace("`", "'") for path in files) if files
                  else "(the conflicting files could not be determined; compare the branch with `%s`)" % base)
        return ("%s `%s` (GitHub says `dirty`), so it is not updated automatically; the branch was not "
                "changed and no agent was started.\n\nConflicting files:\n%s" % (CONFLICT, base, listed))

    def clone_of(self, workdir: str) -> str:
        return os.path.join(workdir, "repos", self.slug)

    def merge_base(self, workdir: str, issue: Dict[str, Any], pr: Dict[str, Any]) -> int:
        number, base, branch = issue["number"], pr["base"]["ref"], pr["head"]["ref"]
        clone, git_ref = self.clone_of(workdir), ["git", "-C", self.clone_of(workdir)] + SAFE_GIT
        with clone_held(workdir, self.slug, number, self.log):
            self.run(git_ref + ["fetch", "--prune", "origin"])
            authors = (self.run(git_ref[:3] + ["log", "--format=%an%x09%ae", "origin/%s..origin/%s" % (base, branch)]) or "").split("\n")
            others = sorted({line for line in authors if line and line != RUNNER_AUTHOR})
            if others:
                self.log("#%d not updated: %s has commits by someone other than the runner (%s)"
                         % (number, branch, ", ".join(a.split("\t")[0] for a in others)))
                return 0
            tip = (self.run(git_ref[:3] + ["rev-parse", "origin/" + branch]) or "").strip()
            if tip != pr["head"]["sha"]:
                self.log("#%d not updated: %s moved since the PR was read; next cycle" % (number, branch))
                return 0
        test = test_command(issue.get("body"))
        os.umask(0o002)  # worktree files must stay writable by the shared group
        self.add_labels(number, RUNNING)
        worktree = shared_dir(workdir, self.slug, "issue-%d" % number)
        with clone_held(workdir, self.slug, number, self.log):
            if os.path.exists(worktree):
                self.kill_agent_processes(prefix=self.issue_prefix(number))
                self.remove_leftover(worktree)
            self.run(["git", "-C", clone, "worktree", "prune"])
            self.run(git_ref + ["worktree", "add", "-B", branch, worktree, "origin/" + branch])
        git = ["git", "--git-dir", os.path.join(clone, ".git", "worktrees", "issue-%d" % number),
               "--work-tree", worktree] + SAFE_GIT
        try:  # no rebase, no force: a merge commit by the runner on top of the reviewed head
            self.run(git + ["merge", "--no-ff", "--no-edit", "-m", "kagari-mvi: merge %s into %s (#%d)" % (base, branch, number),
                            "origin/" + base], cwd=worktree)
        except CommandError as error:
            if "CONFLICT" not in error.output and "Automatic merge failed" not in error.output:
                raise
            self.run(git + ["merge", "--abort"], cwd=worktree)
            raise Blocked(self.conflict_text(workdir, pr)) from error
        sha = self.run(git + ["rev-parse", "HEAD"], cwd=worktree).strip()
        if sha == tip:
            self.log("#%d %s already contains %s; nothing to update" % (number, branch, base))
            self.remove_label(number, RUNNING)
            return 0
        if test is None:
            raise Blocked("The Issue body has no test command to run on the merged commit.")
        code, output = self.run_test(clone, worktree, number, test, issue.get("body"))  # secrets as in run-once (#437)
        if code != 0:  # nothing was pushed: the PR branch is as it was
            raise Blocked("%s\n\n```\n%s\n```" % (TEST_FAILS, tail(output).replace("```", "'''")))
        push_branch(self, workdir, clone, number)
        self.comment(pr["number"], self.update_report(pr["number"], test, sha, output, base))
        self.log("#%d %s updated with %s: %s" % (number, branch, base, sha))
        return self.review_locked(workdir, issue)

    def update_report(self, pr_number: int, test: str, sha: str, output: str, base: str) -> str:
        """The runner's test comment for the merge commit; the declared purposes are the PR's earlier ones."""
        earlier = self.runner_test_report(pr_number)
        purposes = PURPOSES + earlier.split(PURPOSES, 1)[1] if PURPOSES in earlier else "申告なし"
        return ("%s (after merging the latest `%s`; no agent was run).\n\n- tested commit: `%s`\n"
                "- test command: `%s` (run by the runner as the agent user)\n- exit code: 0\n\n```\n%s\n```\n\n%s"
                % (TEST_REPORT_PREFIX, base, sha, test, tail(output).replace("```", "'''"), purposes))
