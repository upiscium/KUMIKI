"""Named numbers shared by more than one KAGARI MVI module (#593). Imports nothing.

Single-use numbers sit at the top of their own module. Changing a value here changes behaviour: this
file only gives the numbers names.

MAX_SLOTS and MAX_WORKERS are guards against a mistyped value (`slots: 1600`), NOT the capacity of any
machine. How many agents a machine can run is set per machine, in `/etc/kagari-mvi/slots` and in the
WORKERS column of the targets file. Do not edit these constants to tune a machine.
MAX_WORKERS must be 9 or less (9 以下): the WORKERS check is a one-digit character class, and
kagari_mvi_service.py refuses to load otherwise.
"""
USAGE_LIMIT_EXIT = 3  # exit code: Claude's usage limit stopped the run (#481); not a failure
TIMEOUT_EXIT = 124  # exit code of `timeout(1)`, also used for a Python-side timeout
NOT_FOUND_EXIT = 127  # exit code for a command that is not installed
OUTER_GRACE_SECONDS = 60  # the Python-side wait is the inner `timeout` plus this
KILL_GRACE_SECONDS = 10  # `timeout -k`: seconds from TERM to KILL
RUN_TOKEN_BYTES = 8  # random bytes in the run marker
GRANT_ID_BYTES = 4  # random bytes in a ledger grant id
BLOCK_PREFIX = "BLOCK "  # prefix of a refusal line printed by EDIT_DIR_SCRIPT
MIN_FIXED_DIRS = 2  # a glob grant needs at least this many fixed leading directories
GRANT_DAYS_DEFAULT = 30  # `--days` default of the ledger CLI
LISTED_COMMAND_FACTOR = 2  # a report lists MAX_LISTED * this many declared commands
SHELL_MAX_DEPTH = 5  # nesting limit of the Bash syntax reader; deeper counts as denied
MAX_ISSUES_DEFAULT = 3  # `--max-issues` default of work-once
HELP_TIMEOUT_SECONDS = 60  # `claude --help` check in `status`
LOGIN_WARN_DAYS = 7  # `status` warns when the Claude login ends within this many days
SECONDS_PER_DAY = 86400
MS_PER_SECOND = 1000.0  # credential timestamps are in milliseconds
# Safety valves, not capacities (see the module docstring).
MAX_SLOTS = 16
MAX_WORKERS = 8  # must be 9 or less (9 以下): the WORKERS check is a one-digit character class [1-N] (#602)
