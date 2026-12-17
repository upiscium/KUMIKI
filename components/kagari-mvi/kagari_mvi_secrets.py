"""Secrets for the runner's own test run (#437): names in the Issue, values in a file a human puts on the host.

The Issue body lists names only (`### 秘密情報`, one `- NAME` per line). The values are in
`/etc/kagari-mvi/secrets/<owner>__<repo>.env`, owned by the runner user with no group or other permission.
The runner reads them just before the test, hands the declared ones to the test process on standard input
(never as command-line arguments), and replaces them by `[secret:NAME]` in the test output before it is
used anywhere. Nothing here starts a process, and no message built here holds a value.
"""
from __future__ import annotations

import os
import re
import stat
from typing import Dict, List, Optional

from kagari_mvi_issue import section_text

HEADING = re.compile(r"^#{2,6}[ \t]*(?:秘密情報|Secrets)[ \t]*$", re.M | re.I)
NAME = re.compile(r"[A-Z][A-Z0-9_]*")  # used with fullmatch: ^[A-Z][A-Z0-9_]*$
# Names the runner, sudo or the test shell set or read for the test: a secret must not replace them.
RESERVED = frozenset((
    "HOME", "PATH", "KAGARI_RUN", "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS",
    "CLAUDE_CONFIG_DIR", "USER", "LOGNAME", "SHELL", "MAIL", "TERM", "PWD", "OLDPWD", "IFS", "ENV", "BASH_ENV",
    "TMPDIR"))
RESERVED_PREFIXES = ("LD_", "GIT_", "SUDO_")
DIR = "/etc/kagari-mvi/secrets"
MIN_LENGTH = 4  # a shorter value would be replaced all over the output, or not hidden at all
SHOWN = 5  # problems listed in one comment
NAMES_PROBLEM = "The Issue's `### 秘密情報` section has lines that cannot be used"  # classify: HUMAN_DECISION
FILE_PROBLEM = "The secrets for the test cannot be used"  # classify: OPERATIONAL
# Put in front of TEST_SCRIPT: every line of standard input is `NAME=value`, exported as it is (no expansion).
READ_ENV = 'while IFS= read -r kv; do export "$kv"; done\n'


class Problem(Exception):
    """The declaration or the file cannot be used; the text names no value."""


def file_path(directory: str, slug: str) -> str:
    return os.path.join(directory, slug + ".env")


def declared(body: Optional[str]) -> List[str]:
    """The declared names, in order and once each. Raises Problem for a line that is not a usable `- NAME`."""
    section = section_text(body, HEADING)
    names: List[str] = []
    bad: List[str] = []
    for index, line in enumerate([text for text in (section or "").splitlines() if text.strip()], start=1):
        found = re.fullmatch(r"\s*[-*][ \t]+(\S+)\s*", line)
        name = found.group(1) if found else ""
        if not NAME.fullmatch(name):  # the line may hold a value by mistake: it is not repeated
            bad.append("line %d is not `- NAME` with a name of the form `^[A-Z][A-Z0-9_]*$`" % index)
        elif name in RESERVED or name.startswith(RESERVED_PREFIXES):
            bad.append("`%s` is a name the runner sets for the test, or starts with `LD_`, `GIT_` or `SUDO_`" % name)
        elif name not in names:
            names.append(name)
    if bad:
        raise Problem("%s: %s. Write one `- NAME` line per secret (names only, never values), then approve again."
                      % (NAMES_PROBLEM, "; ".join(bad[:SHOWN])))
    return names


def parse(text: str) -> Dict[str, str]:
    """`NAME=value` lines; blank lines and `#` lines are skipped. No quotes, no expansion; the last one wins."""
    found: Dict[str, str] = {}
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            found[name] = value
    return found


def load(body: Optional[str], directory: str, slug: str, uid: Optional[int] = None) -> Dict[str, str]:
    """{name: value} of the declared names; {} without a declaration. Raises Problem when they cannot be used."""
    names = declared(body)
    if not names:
        return {}
    path, owner = file_path(directory, slug), os.geteuid() if uid is None else uid
    try:
        values = parse(read_private(path, owner))
        missing = [name for name in names if name not in values]
        if missing:
            raise Problem("the file lacks: %s" % ", ".join("`%s`" % name for name in missing))
        short = [name for name in names if len(values[name]) < MIN_LENGTH]
        if short:
            raise Problem("the value is shorter than %d characters, so it cannot be hidden reliably in the output: %s"
                          % (MIN_LENGTH, ", ".join("`%s`" % name for name in short)))
    except Problem as problem:
        raise Problem(
            "%s: %s. No test was run. Expected: `%s`, a regular file owned by the runner user (`kagari-runner`, uid %d) "
            "with mode 0600 or 0400 (nothing for group and others), in a directory of mode 0700, holding a "
            "`NAME=value` line for every declared name (%s), each value %d characters or longer. Values are never shown."
            % (FILE_PROBLEM, problem, path, owner, ", ".join("`%s`" % name for name in names), MIN_LENGTH)) from None
    return {name: values[name] for name in names}


def read_private(path: str, owner: int) -> str:
    """The text of a regular file owned by `owner` that group and others cannot touch; a link is not followed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise Problem("the file could not be opened (%s)" % (error.strerror or type(error).__name__))
    try:
        status = os.fstat(fd)  # of the opened file: it cannot be swapped between the check and the read
        if not stat.S_ISREG(status.st_mode):
            raise Problem("it is not a regular file")
        if status.st_uid != owner:
            raise Problem("the file is owned by uid %d" % status.st_uid)
        if status.st_mode & 0o077:
            raise Problem("the file's mode is %04o: group or others have a permission" % (status.st_mode & 0o7777))
        with os.fdopen(os.dup(fd), "rb") as handle:
            return handle.read().decode("utf-8")
    except UnicodeDecodeError:
        raise Problem("the file is not UTF-8 text") from None
    finally:
        os.close(fd)


def problem(body: Optional[str], directory: str, slug: str) -> Optional[str]:
    """The reason the Issue cannot start (bad names, or a file that cannot be used), or None."""
    try:
        load(body, directory, slug)
    except Problem as found:
        return str(found)
    return None


def payload(values: Dict[str, str]) -> str:
    """What the test shell reads on standard input (READ_ENV)."""
    return "".join("%s=%s\n" % item for item in values.items())


def redact(text: str, values: Dict[str, str]) -> str:
    """`text` with every value replaced by `[secret:NAME]`, in one pass; the longest value first."""
    if not values or not text:
        return text
    names: Dict[str, str] = {}
    for name in sorted(values):
        names.setdefault(values[name], name)
    pattern = re.compile("|".join(re.escape(value) for value in sorted(names, key=len, reverse=True)))
    return pattern.sub(lambda found: "[secret:%s]" % names[found.group(0)], text)
