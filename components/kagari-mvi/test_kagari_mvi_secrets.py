"""Tests for the secrets of the runner's test run (#437): declaration, host file, injection, redaction, cleanup."""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kagari_mvi as mvi  # noqa: E402
import kagari_mvi_exec as ex  # noqa: E402
import kagari_mvi_host as host  # noqa: E402
import kagari_mvi_owned as owned  # noqa: E402
import kagari_mvi_secrets as secret  # noqa: E402
import kagari_mvi_update_pr as up  # noqa: E402
from kagari_mvi_classify import FIX, STEPS, classify  # noqa: E402
from kagari_mvi_testkit import PLACEMENT, REVIEW_BODY, FakeRunner, edited, issue, labeled, stream  # noqa: E402
from test_kagari_mvi_pi import EVENTS as PI_EVENTS  # noqa: E402
from test_kagari_mvi_update_pr import BODY as UPDATE_BODY, UpdateRunner  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
VALUE = "s3cr3t-Value_437 $(id) 'q' \\n"  # shell characters: handed over as they are
OTHER = "0ther-Value"  # in the file, not declared
SECTION = "\n### 秘密情報\n- API_TOKEN\n"
PRINT = "printf 'token=%s\\n' \"$API_TOKEN\""  # the test command: shows what the test process got
BODY = REVIEW_BODY + PLACEMENT + "### テストコマンド\n```sh\n" + PRINT + "\n```\n"


def put(directory, text="API_TOKEN=%s\nUNUSED=%s\n" % (VALUE, OTHER), mode=0o600, name="o__r.env"):
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, mode)
    return path


def an_issue(body, labels=(mvi.APPROVED,)):
    found = issue(7, list(labels))
    found["body"] = body
    return found


def routes(body):
    return {("GET", "repos/o/r/issues?"): [an_issue(body)], ("GET", "repos/o/r/issues/7/timeline"): [labeled("upiscium")],
            ("GET", "repos/o/r/pulls?"): [], ("POST", "repos/o/r/pulls"): {"number": 70, "html_url": "https://x/pull/70"},
            ("GET", "repos/o/r"): {"default_branch": "main"}, ("POST", "graphql"): edited(None)}


class Real(FakeRunner):
    """A FakeRunner that really runs what `as_agent` builds (the part after `sudo ... --`), with its input."""

    def __call__(self, args, cwd=None, input=None, timeout=None):
        args = list(args)
        if "worktree" in args and "add" in args:
            os.makedirs(args[-2], exist_ok=True)  # the directory git would make
        if args[0] == "sudo" and args[args.index("--") + 1] == "env":
            self.calls.append((args, cwd, input))
            return ex.subprocess_runner(args[args.index("--") + 1:], input=input, timeout=60)
        return super().__call__(args, cwd, input, timeout)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.workdir, self.secrets = os.path.join(self.tmp, "work"), os.path.join(self.tmp, "secrets")
        os.makedirs(self.workdir)
        self.verify = os.path.join(self.workdir, "wt", "o__r", "issue-7.verify")
        self.logs = []

    def worker(self, runner, **kwargs):
        made = mvi.Worker("o/r", run=runner, log=self.logs.append, **kwargs)
        made.secrets_dir, made.slots_path = self.secrets, os.path.join(self.tmp, "no-slots")
        return made

    def written(self):
        """Everything the run left under the work directory and in the log lines, as one text."""
        text = "\n".join(self.logs)
        for top, _, names in os.walk(self.workdir):
            for name in names:
                with open(os.path.join(top, name), encoding="utf-8", errors="replace") as handle:
                    text += top + "/" + name + "\n" + handle.read()
        return text

    def comments(self, runner, number):
        return [body["body"] for body in runner.api_calls("POST", "repos/o/r/issues/%d/comments" % number)]

    def sent(self, runner):
        """Every argv and every input the worker handed out, except the input of the runner's own test run."""
        return json.dumps([(args, None if ".verify" in " ".join(args) and args[0] == "sudo" and "env" in args else given)
                           for args, _, given in runner.calls], ensure_ascii=False, default=str)


class DeclarationTest(unittest.TestCase):
    def test_names_are_read_in_order_and_once(self):
        self.assertEqual(secret.declared("x\n### 秘密情報\n- API_TOKEN\n\n* DB_URL2\n- API_TOKEN\n### 次\n- NOT_ONE\n"),
                         ["API_TOKEN", "DB_URL2"])
        self.assertEqual(secret.declared("## Secrets\n- A\n"), ["A"])

    def test_no_heading_or_an_empty_section_declares_nothing(self):
        for body in (None, "", "text 秘密情報\n- API_TOKEN\n", "### 秘密情報\n\n### 次\n- X\n"):
            self.assertEqual(secret.declared(body), [], body)

    def test_refused_names_raise_and_a_value_written_by_mistake_is_not_repeated(self):  # AC4
        for line in ("- HOME", "- PATH", "- KAGARI_RUN", "- LD_PRELOAD", "- GIT_DIR", "- CLAUDE_CONFIG_DIR", "- IFS",
                     "- api_token", "- 1TOKEN", "- A-B", "- API_TOKEN=hunter22", "API_TOKEN", "- A B", "- `A`"):
            with self.assertRaises(secret.Problem, msg=line) as caught:
                secret.declared("### 秘密情報\n- GOOD\n%s\n" % line)
            self.assertTrue(str(caught.exception).startswith(secret.NAMES_PROBLEM))
            self.assertNotIn("hunter22", str(caught.exception))
        self.assertIn("`PATH`", str(self.problem("- PATH")))
        self.assertIn("line 2", str(self.problem("- OK\n- bad name")))

    def problem(self, lines):
        with self.assertRaises(secret.Problem) as caught:
            secret.declared("### 秘密情報\n%s\n" % lines)
        return caught.exception

    def test_both_kinds_of_stop_are_classified(self):  # AC4
        self.assertEqual(classify("start", None, secret.NAMES_PROBLEM + ": x"), ("HUMAN_DECISION", FIX))
        self.assertEqual(classify("update", ex.Blocked(secret.NAMES_PROBLEM + ": x")), ("HUMAN_DECISION", FIX))
        for stage, error, text in (("start", None, secret.FILE_PROBLEM + ": x"),
                                   ("test", ex.Blocked(secret.FILE_PROBLEM + ": x"), "")):
            self.assertEqual(classify(stage, error, text), ("OPERATIONAL", STEPS["secrets"]))


class FileTest(Case):
    BODY = "### 秘密情報\n- API_TOKEN\n- DB_URL\n"

    def load(self, **kwargs):
        return secret.load(self.BODY, self.secrets, "o__r", **kwargs)

    def refused(self, **kwargs):
        with self.assertRaises(secret.Problem) as caught:
            self.load(**kwargs)
        text = str(caught.exception)
        self.assertTrue(text.startswith(secret.FILE_PROBLEM))
        for word in (os.path.join(self.secrets, "o__r.env"), "kagari-runner", "0600 or 0400", "0700", "`API_TOKEN`",
                     "`DB_URL`", "No test was run"):
            self.assertIn(word, text)
        for value in (VALUE, OTHER, "postgres://u:pw@h/db", "abc"):
            self.assertNotIn(value, text)
        return text

    def test_only_the_declared_names_are_returned_and_the_text_is_not_interpreted(self):
        put(self.secrets, "# API_TOKEN=comment\n\nAPI_TOKEN=%s\nDB_URL=\"a=b\" \nUNUSED=%s\nexport X=1\r\n" % (VALUE, OTHER))
        self.assertEqual(self.load(), {"API_TOKEN": VALUE, "DB_URL": "\"a=b\" "})

    def test_modes_0600_and_0400_are_accepted(self):
        for mode in (0o600, 0o400):
            put(self.secrets, "API_TOKEN=%s\nDB_URL=postgres://u:pw@h/db\n" % VALUE, mode)
            self.assertEqual(sorted(self.load()), ["API_TOKEN", "DB_URL"])
            os.chmod(os.path.join(self.secrets, "o__r.env"), 0o600)

    def test_a_missing_file_or_a_missing_name_is_refused(self):  # AC4
        self.assertIn("could not be opened", self.refused())
        put(self.secrets, "API_TOKEN=%s\n#DB_URL=postgres://u:pw@h/db\n" % VALUE)
        self.assertIn("the file lacks: `DB_URL`", self.refused())

    def test_a_file_open_to_group_or_others_is_refused(self):  # AC4
        for mode in (0o640, 0o604, 0o620, 0o601, 0o660, 0o644):
            put(self.secrets, "API_TOKEN=%s\nDB_URL=postgres://u:pw@h/db\n" % VALUE, mode)
            self.assertIn("mode is %04o" % mode, self.refused())

    def test_another_owner_a_link_and_a_directory_are_refused(self):  # AC4
        path = put(self.secrets, "API_TOKEN=%s\nDB_URL=postgres://u:pw@h/db\n" % VALUE)
        self.assertEqual(sorted(self.load(uid=os.geteuid())), ["API_TOKEN", "DB_URL"])
        self.assertIn("owned by uid %d" % os.geteuid(), self.refused(uid=os.geteuid() + 1))
        os.rename(path, path + ".real")
        os.symlink(path + ".real", path)
        self.assertIn("could not be opened", self.refused())
        os.remove(path)
        os.mkdir(path, 0o700)
        self.assertIn("not a regular file", self.refused())

    def test_a_value_shorter_than_four_characters_is_refused(self):  # AC4
        put(self.secrets, "API_TOKEN=abc\nDB_URL=postgres://u:pw@h/db\n")
        self.assertIn("shorter than 4 characters", self.refused())
        put(self.secrets, "API_TOKEN=\nDB_URL=postgres://u:pw@h/db\n")
        self.assertIn("`API_TOKEN`", self.refused())
        put(self.secrets, "API_TOKEN=abcd\nDB_URL=postgres://u:pw@h/db\n")
        self.assertEqual(self.load()["API_TOKEN"], "abcd")

    def test_no_declaration_reads_nothing(self):  # AC5
        with mock.patch.object(secret, "read_private", side_effect=AssertionError("read")):
            self.assertEqual(secret.load("no section", self.secrets, "o__r"), {})
            self.assertIsNone(secret.problem("no section", self.secrets, "o__r"))


class RedactTest(unittest.TestCase):
    def test_every_value_becomes_its_name_and_the_longest_wins(self):  # AC3
        values = {"A": "abcd", "B": "abcdefgh", "C": "x.y*z", "D": "secret"}
        self.assertEqual(secret.redact("1 abcd 2 abcdefgh 3 x.y*z xAyBz abcdabcd", values),
                         "1 [secret:A] 2 [secret:B] 3 [secret:C] xAyBz [secret:A][secret:A]")
        self.assertEqual(secret.redact("my secret", values), "my [secret:D]")  # the marker itself is not redone
        self.assertEqual(secret.redact("nothing here", values), "nothing here")
        self.assertEqual(secret.redact("abcd", {}), "abcd")

    def test_the_payload_is_one_line_per_name(self):
        self.assertEqual(secret.payload({"A": "v w", "B": "x=y"}), "A=v w\nB=x=y\n")


class RunOnceTest(Case):
    """run-once with the gh/git calls faked and the agent-side processes really run (fake `claude`)."""

    def claude(self, text):
        """An executable that records its environment, arguments and standard input, then answers `text`."""
        out = os.path.join(self.tmp, "claude-seen")
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "answer"), "w", encoding="utf-8") as handle:
            handle.write(stream(text))
        path = os.path.join(self.tmp, "claude")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nenv >> %s/env\nprintf '%%s\\n' \"$@\" >> %s/args\ncat >> %s/stdin\ncat %s/answer\n"
                         % (out, out, out, out))
        os.chmod(path, 0o755)
        return path

    def seen(self):
        out = os.path.join(self.tmp, "claude-seen")
        found = {}
        for name in ("env", "args", "stdin"):
            with open(os.path.join(out, name), encoding="utf-8") as handle:
                found[name] = handle.read()
        return found

    def run_once(self, body, fail=None):
        runner = Real(routes(body), fail=fail, outputs={"diff --cached --name-only": " M a.py", "rev-parse HEAD": "abc123\n"})
        worker = self.worker(runner, claude=self.claude("done\ntests:\n- t: x (AC1)\nuntested: none\nstatus: COMPLETED"))
        return worker.run_once(["upiscium"], self.workdir), runner

    def test_a_pi_run_gets_the_value_only_in_its_test_too(self):  # AC2
        put(self.secrets)
        out, pi = os.path.join(self.tmp, "pi-seen"), os.path.join(self.tmp, "pi")
        os.makedirs(out)
        for path, text in ((os.path.join(out, "answer"), PI_EVENTS), (pi + ".info", pi + "\n1.6.0\n"), (pi, (
                "#!/bin/sh\nif [ \"$1\" = --version ]; then echo 1.6.0; exit 0; fi\nenv >> %s/env\n"
                "printf '%%s\\n' \"$@\" >> %s/args\ncat %s/answer\n" % (out, out, out)))):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
        os.chmod(pi, 0o755)
        runner = Real(routes(BODY + "\n### 実行役：pi\n" + SECTION),
                      outputs={"diff --cached --name-only": " M a.py", "rev-parse HEAD": "abc123\n"})
        worker = self.worker(runner)
        worker.pi_info_path = pi + ".info"
        self.assertEqual(worker.run_once(["upiscium"], self.workdir), 0)
        self.assertIn("token=[secret:API_TOKEN]\n", self.comments(runner, 70)[0])
        seen = ""
        for name in ("env", "args"):
            with open(os.path.join(out, name), encoding="utf-8") as handle:
                seen += handle.read()
        self.assertIn("KAGARI_RUN=o__r:7:agent:", seen)  # Pi really ran and was recorded
        self.assertIn("Issue #7", seen)
        for text in (seen, self.written(), self.sent(runner), "\n".join(self.comments(runner, 70))):
            self.assertNotIn("s3cr3t-Value_437", text)
            self.assertNotIn(OTHER, text)
        self.assertNotIn("API_TOKEN=", seen)

    def test_the_test_process_gets_the_value_and_the_agent_and_every_output_do_not(self):  # AC2, AC3, AC6
        put(self.secrets)
        code, runner = self.run_once(BODY + SECTION)
        self.assertEqual(code, 0)
        report = self.comments(runner, 70)[0]
        self.assertIn("token=[secret:API_TOKEN]\n", report)  # the test process had the value, and printed it
        agent = self.seen()
        self.assertIn("KAGARI_RUN=o__r:7:agent:", agent["env"])  # the agent process really ran and was recorded
        self.assertIn("Issue #7", agent["stdin"])
        for where, text in (("agent environment", agent["env"]), ("agent input", agent["stdin"]),
                            ("agent arguments", agent["args"]), ("comments", "\n".join(self.comments(runner, 70))),
                            ("logs and files", self.written()), ("argv and other inputs", self.sent(runner))):
            self.assertNotIn(VALUE, text, where)
            self.assertNotIn(json.dumps(VALUE)[1:-1], text, where)
            self.assertNotIn(OTHER, text, where)
        self.assertNotIn("API_TOKEN=", agent["env"])
        test = [(args, given) for args, _, given in runner.calls if args[0] == "sudo" and args[-3].endswith(".verify")]
        self.assertEqual([given for _, given in test], ["API_TOKEN=%s\n" % VALUE])  # standard input only; UNUSED is not sent
        self.assertEqual(test[0][0][test[0][0].index("-c") + 1], secret.READ_ENV + ex.TEST_SCRIPT)
        self.assertFalse(os.path.exists(self.verify))  # AC6: deleted right after the test
        self.assertIn(mvi.IMPLEMENTED, runner.added_labels())

    def test_without_the_section_nothing_is_sent_hidden_or_deleted(self):  # AC5 (and the control of AC2, AC3, AC6)
        put(self.secrets)  # the file is there, but the Issue does not declare it
        code, runner = self.run_once(BODY.replace(PRINT, PRINT + "; echo " + OTHER))
        self.assertEqual(code, 0)
        self.assertIn("token=\n%s\n" % OTHER, self.comments(runner, 70)[0])  # no value, and nothing replaced
        test = [(args, given) for args, _, given in runner.calls if args[0] == "sudo" and args[-3].endswith(".verify")]
        self.assertEqual([given for _, given in test], [None])
        self.assertEqual(test[0][0][test[0][0].index("-c") + 1:-3], [ex.TEST_SCRIPT, "sh"])
        self.assertTrue(os.path.isdir(self.verify))  # kept as before
        self.assertEqual(len([a for a, _, _ in runner.calls if a[0] == "sudo"]), 3)  # Claude, kill leftovers, the test

    def test_the_calls_without_the_section_do_not_depend_on_the_secrets_file(self):  # AC5
        def calls():
            self.setUp()
            _, runner = self.run_once(BODY)
            flat = json.dumps([(args, given) for args, _, given in runner.calls], default=str)
            return re.sub(r"(agent|test):[0-9a-f]+", r"\1:MARK", flat.replace(self.tmp, "TMP")), self.comments(runner, 70)
        without = calls()
        with mock.patch.object(secret, "read_private", side_effect=AssertionError("the file was read")):
            self.assertEqual(calls(), without)
        self.assertNotIn(json.dumps(secret.READ_ENV)[1:-1], without[0])

    def test_a_failing_test_is_reported_with_the_value_hidden_and_the_checkout_deleted(self):  # AC3, AC6
        put(self.secrets)
        code, runner = self.run_once(BODY.replace(PRINT, PRINT + "; exit 3") + SECTION)
        self.assertEqual(code, 1)
        report = self.comments(runner, 70)[0]
        self.assertIn("exit code: 3", report)
        self.assertIn("token=[secret:API_TOKEN]", report)
        self.assertNotIn(VALUE, "\n".join(self.comments(runner, 70) + self.comments(runner, 7)) + self.written())
        self.assertFalse(os.path.exists(self.verify))

    def test_each_unusable_declaration_or_file_stops_before_the_agent_and_the_test(self):  # AC4
        good = "API_TOKEN=%s\n" % VALUE
        for section, text, mode, kind, word in (
                (SECTION, None, 0o600, "OPERATIONAL", "could not be opened"),
                (SECTION, "OTHER_NAME=%s\n" % VALUE, 0o600, "OPERATIONAL", "the file lacks: `API_TOKEN`"),
                (SECTION, good, 0o640, "OPERATIONAL", "mode is 0640"), (SECTION, good, 0o604, "OPERATIONAL", "mode is 0604"),
                (SECTION, "API_TOKEN=abc\n", 0o600, "OPERATIONAL", "shorter than 4"),
                ("\n### 秘密情報\n- PATH\n", good, 0o600, "HUMAN_DECISION", "`PATH`"),
                ("\n### 秘密情報\n- LD_PRELOAD\n", good, 0o600, "HUMAN_DECISION", "`LD_PRELOAD`"),
                ("\n### 秘密情報\n- GIT_SSH\n", good, 0o600, "HUMAN_DECISION", "`GIT_SSH`"),
                ("\n### 秘密情報\n- api_token\n", good, 0o600, "HUMAN_DECISION", "line 1")):
            with self.subTest(section=section, text=text, mode=mode):
                self.setUp()
                if text is not None:
                    put(self.secrets, text, mode)
                code, runner = self.run_once(BODY + section)
                self.assertEqual(code, 0)
                comment = self.comments(runner, 7)[0]
                self.assertTrue(comment.startswith("kagari-mvi: blocked [%s] before start." % kind), comment)
                self.assertIn(word, comment)
                self.assertNotIn(VALUE, comment + self.written())
                self.assertEqual([a for a, _, _ in runner.calls if a[0] != "gh"], [])  # no agent, no git, no test
                self.assertFalse(os.path.exists(os.path.join(self.tmp, "claude-seen", "env")))
                self.assertEqual(runner.added_labels(), [mvi.BLOCKED])

    def test_a_file_that_became_unusable_after_the_start_stops_before_the_test(self):  # AC4
        for change, kind in ((lambda path: os.remove(path), "OPERATIONAL"), (lambda path: os.chmod(path, 0o644), "OPERATIONAL"),
                             (lambda path: put(self.secrets, "API_TOKEN=abc\n"), "OPERATIONAL")):
            self.setUp()
            path = put(self.secrets)
            runner = Real(routes(BODY + SECTION))
            worker = self.worker(runner)
            change(path)
            with self.assertRaises(ex.Blocked) as caught:
                worker.run_test(os.path.join(self.workdir, "repos", "o__r"), self.verify[:-len(".verify")], 7, PRINT, BODY + SECTION)
            self.assertEqual(classify("test", caught.exception)[0], kind)
            self.assertNotIn(VALUE, str(caught.exception))
            self.assertEqual(runner.calls, [])  # nothing ran: no kill, no checkout, no test
        with self.assertRaises(ex.Blocked) as caught:  # a body that changed to a refused name (update-once)
            worker.run_test("c", "w", 7, PRINT, BODY + "\n### 秘密情報\n- HOME\n")
        self.assertEqual(classify("update", caught.exception)[0], "HUMAN_DECISION")
        self.assertEqual(runner.calls, [])

    def test_a_checkout_that_cannot_be_deleted_is_logged_and_the_result_is_kept(self):  # AC6
        put(self.secrets)
        runner = Real(routes(BODY + SECTION), fail={"-exec chmod u+rwx,g+rwx": "find: '%s': Permission denied" % VALUE})
        worker = self.worker(runner)
        code, output = worker.run_test(os.path.join(self.workdir, "repos", "o__r"), self.verify[:-len(".verify")], 7,
                                       PRINT, BODY + SECTION)
        self.assertEqual((code, output), (0, "token=[secret:API_TOKEN]\n"))
        self.assertTrue(os.path.isdir(self.verify))  # left for the next run or cleanup-once
        self.assertEqual(len(self.logs), 1)
        self.assertIn("could not delete %s after a test with secrets" % self.verify, self.logs[0])
        self.assertNotIn(VALUE, self.logs[0])

    def test_the_test_is_stopped_by_its_mark_before_the_checkout_is_deleted(self):  # AC6
        put(self.secrets)
        runner = Real(routes(BODY + SECTION))
        self.worker(runner).run_test("c", self.verify[:-len(".verify")], 7, PRINT, BODY + SECTION)
        after = [args for args, _, _ in runner.calls if args[0] == "sudo"]
        mark = next(a for a in after[1] if a.startswith("KAGARI_RUN="))[len("KAGARI_RUN="):]
        self.assertEqual(after[2][-3:], ["sh", "exact", mark])
        self.assertEqual(after[3][6:8], ["find", self.verify])


class ReviewInputTest(Case):
    """What the reviewer gets is the runner's comment, where the value is already hidden."""

    def review(self, reviewer):
        put(self.secrets)
        body = BODY + SECTION
        first = Real(routes(body), outputs={"diff --cached --name-only": " M a.py", "rev-parse HEAD": "abc123\n",
                                            "stream-json": stream("done\nstatus: COMPLETED")})
        self.assertEqual(self.worker(first).run_test("c", self.verify[:-len(".verify")], 7, PRINT, body)[1],
                         "token=[secret:API_TOKEN]\n")
        report = ex.report(PRINT, 0, "token=[secret:API_TOKEN]\n", ex.agent_outcome(stream("status: COMPLETED"), False), "abc123")
        runner = FakeRunner({
            ("GET", "repos/o/r/issues?"): [an_issue(body, (mvi.APPROVED, mvi.IMPLEMENTED))],
            ("GET", "repos/o/r/pulls?"): [{"number": 70}], ("DIFF", "repos/o/r/pulls/70"): "+def greet(): ...\n",
            ("GET", "repos/o/r/pulls/70"): {"number": 70, "head": {"sha": "abc123"}, "base": {"sha": "base123", "repo": {"default_branch": "main"}}},
            ("GET", "user"): {"login": "runner"},
            ("GET", "repos/o/r/issues/70/comments"): [{"user": {"login": "runner"}, "body": report}]},
            outputs={"stream-json": stream("AC1: PASS — a\nAC2: PASS — b\nTESTS: PASS — c")})
        self.worker(runner, reviewer=reviewer).review_once(self.workdir)
        return runner

    def test_claude_and_tsumgi_get_the_marker_and_never_the_value(self):  # AC2, AC3
        for reviewer, command in (("claude", "stream-json"), ("tsumgi", "curl")):
            self.setUp()
            runner = self.review(reviewer)
            asked = [(args, given) for args, _, given in runner.calls if command in args]
            self.assertEqual(len(asked), 1, reviewer)
            self.assertIn("token=[secret:API_TOKEN]", asked[0][1])
            everything = json.dumps([(args, given) for args, _, given in runner.calls], ensure_ascii=False, default=str)
            for hidden in (VALUE, json.dumps(VALUE)[1:-1], json.dumps(json.dumps(VALUE)[1:-1])[1:-1], OTHER):
                self.assertNotIn(hidden, everything + self.written(), reviewer)
            self.assertNotIn("API_TOKEN=", " ".join(asked[0][0]))  # not in the reviewer's environment or arguments
            self.assertFalse(any(given and given.startswith("API_TOKEN=") for _, _, given in runner.calls
                                 if isinstance(given, str)))


class UpdateOnceTest(Case):
    BODY = UPDATE_BODY + SECTION
    NEEDLE = ".verify python3 -m unittest 1800"

    def update(self, runner):
        runner.issue["body"] = self.BODY
        worker = self.worker(runner)
        with mock.patch.object(up.time, "sleep"):
            return worker.update_once(self.workdir)

    def test_the_test_of_the_merge_commit_gets_the_value_on_stdin_and_the_comment_hides_it(self):  # AC2, AC3, AC6
        put(self.secrets)
        runner = UpdateRunner()
        runner.outputs[self.NEEDLE] = "ok %s\n" % VALUE
        self.assertEqual(self.update(runner), 0)
        test = [(args, given) for args, _, given in runner.calls if self.NEEDLE in " ".join(args)]
        self.assertEqual([given for _, given in test], ["API_TOKEN=%s\n" % VALUE])
        self.assertIn(secret.READ_ENV + ex.TEST_SCRIPT, test[0][0])
        report = [b for b in runner.pr_comments() if b.startswith(mvi.TEST_REPORT_PREFIX)][0]
        self.assertIn("ok [secret:API_TOKEN]", report)
        self.assertNotIn(VALUE, "\n".join(runner.pr_comments() + runner.issue_comments()) + self.written())
        others = json.dumps([(a, None if self.NEEDLE in " ".join(a) else g) for a, _, g in runner.calls],
                            ensure_ascii=False, default=str)
        self.assertNotIn(json.dumps(VALUE)[1:-1], others)  # no argv, and no input but the test's own
        self.assertNotIn("s3cr3t-Value_437", others)
        self.assertFalse(os.path.exists(self.verify))
        self.assertEqual(len(runner.commands("push")), 1)

    def test_a_failing_test_of_the_merge_commit_blocks_with_the_value_hidden(self):  # AC3, AC6
        put(self.secrets)
        runner = UpdateRunner(fail={self.NEEDLE: "FAILED %s" % VALUE})
        self.assertEqual(self.update(runner), 1)
        self.assertIn("FAILED [secret:API_TOKEN]", runner.issue_comments()[0])
        self.assertNotIn(VALUE, "\n".join(runner.issue_comments()) + self.written())
        self.assertFalse(os.path.exists(self.verify))
        self.assertEqual(runner.commands("push"), [])

    def test_a_missing_file_blocks_as_operational_without_a_test_or_a_push(self):  # AC4
        runner = UpdateRunner()
        self.assertEqual(self.update(runner), 1)
        self.assertTrue(runner.issue_comments()[0].startswith("kagari-mvi: blocked [OPERATIONAL] at stage `update`."))
        self.assertIn(STEPS["secrets"], runner.issue_comments()[0])
        self.assertEqual([a for a, _, _ in runner.calls if self.NEEDLE in " ".join(a)], [])
        self.assertEqual(runner.commands("push"), [])

    def test_without_the_section_update_once_runs_the_test_as_before(self):  # AC5
        put(self.secrets)
        runner = UpdateRunner()
        runner.outputs[self.NEEDLE] = "ok %s\n" % VALUE
        worker = self.worker(runner)
        with mock.patch.object(up.time, "sleep"):
            self.assertEqual(worker.update_once(self.workdir), 0)
        test = [(args, given) for args, _, given in runner.calls if self.NEEDLE in " ".join(args)]
        self.assertEqual([given for _, given in test], [None])
        self.assertIn(ex.TEST_SCRIPT, test[0][0])
        self.assertIn("ok %s" % VALUE, [b for b in runner.pr_comments() if b.startswith(mvi.TEST_REPORT_PREFIX)][0])
        self.assertTrue(os.path.isdir(self.verify))


@unittest.skipUnless(shutil.which("git"), "needs git")
class CommitTest(Case):
    """Real git and a real test process: the commit is made before the value is handed out, and holds none of it."""

    def setUp(self):
        super().setUp()
        self.clone = os.path.join(self.workdir, "repos", "o__r")
        self.worktree = os.path.join(self.workdir, "wt", "o__r", "issue-7")
        os.makedirs(self.clone)
        self.calls = []
        for args in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "base"],
                     ["worktree", "add", "-q", "-B", "kagari/issue-7", self.worktree]):
            subprocess.run(["git", "-C", self.clone] + ex.SAFE_GIT + args, check=True, capture_output=True)
        self.git = ["git", "--git-dir", os.path.join(self.clone, ".git", "worktrees", "issue-7"), "--work-tree", self.worktree]

    def run_command(self, args, cwd=None, input=None, timeout=None):
        args = list(args)
        self.calls.append((args, input))
        if args[0] == "sudo":  # only what as_agent builds is run; kill and find are not needed here
            return ex.subprocess_runner(args[args.index("--") + 1:], input=input, timeout=60) if "env" in args[:8] else ""
        return ex.subprocess_runner(args, cwd=cwd, input=input, timeout=60)

    def history(self):
        return subprocess.run(self.git + ["log", "--all", "-p", "--format=%H %B"], capture_output=True, text=True, check=True).stdout

    def objects(self):
        return subprocess.run(["git", "-C", self.clone, "count-objects", "-v"], capture_output=True, text=True, check=True).stdout

    def test_the_commit_is_made_first_and_the_value_reaches_neither_it_nor_the_worktree(self):  # AC1, AC6
        put(self.secrets)
        seen = os.path.join(self.tmp, "seen")
        test = ("printf '%%s' \"$API_TOKEN\" > leaked.txt; printf '%%s' \"$API_TOKEN\" > %s; cat app.txt; "
                "printf 'got %%s\n' \"$API_TOKEN\"" % seen)
        worker = self.worker(self.run_command)
        with open(os.path.join(self.worktree, "app.txt"), "w") as handle:
            handle.write("the change\n")
        sha, _ = worker.commit_changes(self.clone, self.worktree, 7)
        committed, before = len(self.calls), (self.history(), self.objects())
        self.assertIn("the change", before[0])
        code, output = worker.run_test(self.clone, self.worktree, 7, test, BODY + SECTION)
        self.assertEqual((code, output), (0, "the change\ngot [secret:API_TOKEN]\n"))
        with open(seen) as handle:
            self.assertEqual(handle.read(), VALUE)  # the test process really had the value, unchanged
        self.assertTrue(all(given is None for _, given in self.calls[:committed]))  # nothing was handed out before the commit
        handed = [args for args, given in self.calls if given]
        self.assertEqual(len(handed), 1)  # one process only: the runner's test, in the .verify checkout
        self.assertEqual((handed[0][0], handed[0][-3]), ("sudo", self.worktree + ".verify"))
        self.assertNotIn("s3cr3t-Value_437", json.dumps([args for args, _ in self.calls]))  # no command-line argument
        self.assertEqual((self.history(), self.objects()), before)  # no new commit, no new object
        self.assertNotIn(VALUE, self.history())
        self.assertFalse(os.path.exists(self.worktree + ".verify"))  # leaked.txt went with the checkout
        self.assertEqual(sorted(os.listdir(self.worktree)), [".git", "app.txt"])
        self.assertEqual(worker.commit_changes(self.clone, self.worktree, 7), (None, []))  # nothing left to commit
        self.assertEqual(subprocess.run(self.git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(), sha)

    def test_a_timed_out_test_is_reported_hidden_and_its_checkout_is_deleted(self):  # AC3, AC6
        put(self.secrets)
        worker = self.worker(self.run_command)
        with open(os.path.join(self.worktree, "app.txt"), "w") as handle:
            handle.write("x\n")
        worker.commit_changes(self.clone, self.worktree, 7)
        with mock.patch.object(ex, "TEST_TIMEOUT", 1):
            code, output = worker.run_test(self.clone, self.worktree, 7, "printf 't %s\n' \"$API_TOKEN\" | tee out.txt; sleep 30",
                                           BODY + SECTION)
        self.assertEqual((code, output), (124, "t [secret:API_TOKEN]\n"))
        self.assertFalse(os.path.exists(self.worktree + ".verify"))

    def test_without_the_section_the_same_test_sees_no_value_and_the_checkout_stays(self):  # AC5
        put(self.secrets)
        worker = self.worker(self.run_command)
        with open(os.path.join(self.worktree, "app.txt"), "w") as handle:
            handle.write("x\n")
        worker.commit_changes(self.clone, self.worktree, 7)
        for body in (None, BODY):
            self.assertEqual(worker.run_test(self.clone, self.worktree, 7, "echo \"got $API_TOKEN\"; echo " + OTHER, body),
                             (0, "got \n%s\n" % OTHER))
            self.assertEqual(sorted(os.listdir(self.worktree + ".verify")), ["app.txt"])
        self.assertTrue(all(given is None for _, given in self.calls))


class PlaceTest(unittest.TestCase):
    def test_the_module_makes_only_the_directory_for_the_runner(self):
        data = json.loads(owned.dump())
        self.assertEqual(data["secretsDir"], {"path": "/etc/kagari-mvi/secrets", "mode": "700", "owner": "kagari-runner",
                                              "group": "kagari-runner"})
        self.assertEqual(secret.file_path(secret.DIR, "upiscium__SAYORI"), "/etc/kagari-mvi/secrets/upiscium__SAYORI.env")
        self.assertEqual(mvi.Worker("upiscium/SAYORI").secrets_dir, "/etc/kagari-mvi/secrets")
        with open(os.path.join(HERE, "module.nix"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("(owned.dirs ++ [ owned.secretsDir ])", text.split("systemd.tmpfiles.rules =")[1].split("\n")[0])
        self.assertNotIn(".env", text)  # no file is made, so no value goes to the nix store
        self.assertNotIn("/etc/kagari-mvi/secrets", host.DIRS)  # the imperative install is as before
        self.assertEqual(stat.S_IMODE(int(data["secretsDir"]["mode"], 8)) & 0o077, 0)


class ReadmeTest(unittest.TestCase):
    def test_readme_explains_the_secrets_and_their_limits(self):  # AC7
        with open(os.path.join(HERE, "README.md"), encoding="utf-8") as handle:
            text = handle.read()
        section = text.split("\n### 秘密情報\n", 1)[1].split("\n## ", 1)[0]
        for word in ("- NAME", "^[A-Z][A-Z0-9_]*$", "`LD_`", "`GIT_`", "/etc/kagari-mvi/secrets/<owner>__<repo>.env",
                     "upiscium__SAYORI.env", "0700", "0600", "0400", "kagari-runner", "systemd.tmpfiles", "nix store",
                     "[secret:NAME]", "4 文字未満", "標準入力", "コマンドライン引数", "update-once", ".verify",
                     "blocked [OPERATIONAL]", "blocked [HUMAN_DECISION]", "既知の限界", "ADR-0009 D1-3",
                     "GitHub Actions", "KAGARI は防ぎません", "#437"):
            self.assertIn(word, section, word)


if __name__ == "__main__":
    unittest.main()
