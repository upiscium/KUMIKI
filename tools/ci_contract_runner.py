#!/usr/bin/env python3
"""Deterministic, exhaustive unittest runner for the KAGARI contract suite.

This runner (a single shard since ADR-0015 stage 4d) intentionally does not weaken unittest discovery,
skip handling, or failure propagation. The entire suite is discovered on every shard.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = ROOT / "tests"
# python3 tools/ci_contract_runner.py starts with tools/ in sys.path; the
# original python3 -m unittest invocation also exposes repository root.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SHARDS = 1
MAX_REPORT_BYTES = 8 * 1024 * 1024
_REPORT_FIELDS = frozenset({
    "schema_version", "shard", "shards", "inventory_digest",
    "tests_discovered", "selected_count", "selected_ids", "tests_run",
    "skipped", "skipped_ids", "unexpected_skip_ids", "failures",
    "errors", "unexpected_successes", "successful", "wall_seconds",
    "individual_test_seconds",
})
_REPORT_COUNTS = frozenset({
    "shard", "shards", "tests_discovered", "selected_count",
    "tests_run", "skipped", "failures", "errors", "unexpected_successes",
})

# Existing CI skips are environment/tooling-gated, not authorization to skip
# additional contract tests silently. Reviewed changes may update this set.
KNOWN_CI_SKIP_IDS = frozenset()


class DiscoveryError(RuntimeError):
    """The canonical suite could not be enumerated completely and uniquely."""


def flatten(suite: unittest.TestSuite):
    for entry in suite:
        if isinstance(entry, unittest.TestSuite):
            yield from flatten(entry)
        else:
            yield entry


def discover() -> list[unittest.TestCase]:
    loader = unittest.TestLoader()
    suite = loader.discover(str(TEST_DIR), pattern="test*.py", top_level_dir=str(TEST_DIR))
    if loader.errors:
        raise DiscoveryError("suite imports failed:\n" + "\n".join(loader.errors))
    tests = list(flatten(suite))
    identifiers = [test.id() for test in tests]
    if not tests or len(identifiers) != len(set(identifiers)):
        raise DiscoveryError("empty suite or duplicated test IDs")
    for identifier in identifiers:
        module = identifier.split(".", 1)[0]
        if not module.startswith("test_") or not (TEST_DIR / (module + ".py")).is_file():
            raise DiscoveryError("test cannot be bound to one local test module: " + identifier)
    return tests


def inventory_digest(identifiers: list[str]) -> str:
    return hashlib.sha256(("\n".join(sorted(identifiers)) + "\n").encode("utf-8")).hexdigest()


def assignments(identifiers: list[str], shard_count: int = SHARDS) -> dict[str, int]:
    """Assign each exact test ID to the single shard."""
    if shard_count != SHARDS:
        raise DiscoveryError(f"expected exactly {SHARDS} independent shards")
    if not identifiers or len(set(identifiers)) != len(identifiers):
        raise DiscoveryError("empty or duplicated test ID inventory")
    by_id = {identifier: 0 for identifier in identifiers}
    chunks = [[identifier for identifier in identifiers if by_id[identifier] == shard]
              for shard in range(SHARDS)]
    if not all(chunks):
        raise DiscoveryError("an expected CI shard is empty")
    return by_id


def plan(tests: list[unittest.TestCase]) -> dict:
    identifiers = [test.id() for test in tests]
    mapping = assignments(identifiers)
    counts = Counter(mapping[identifier] for identifier in identifiers)
    by_file: dict[int, set[str]] = {}
    for identifier, shard in mapping.items():
        by_file.setdefault(shard, set()).add(identifier.split(".", 1)[0])
    return {
        "schema_version": 1,
        "inventory_digest": inventory_digest(identifiers),
        "tests_discovered": len(identifiers),
        "modules_discovered": len({x.split(".", 1)[0] for x in identifiers}),
        "shards": SHARDS,
        "selected_counts": {str(shard): counts[shard] for shard in range(SHARDS)},
        "modules": {str(shard): sorted(by_file.get(shard, set())) for shard in range(SHARDS)},
    }


def _closed_json_pairs(pairs: list[tuple[str, object]]) -> dict:
    """Reject duplicate receipt keys at every JSON nesting level."""
    value = {}
    for key, item in pairs:
        if key in value:
            raise DiscoveryError("duplicate receipt JSON key")
        value[key] = item
    return value


def _reject_nonfinite_json(_value: str) -> None:
    raise DiscoveryError("non-finite JSON number in receipt")


def read_report(path: Path) -> dict:
    """Bound and strictly parse one untrusted downloaded CI artifact."""
    if not path.is_file() or path.is_symlink():
        raise DiscoveryError("receipt is not a regular file")
    if path.stat().st_size > MAX_REPORT_BYTES:
        raise DiscoveryError("receipt size limit exceeded")
    try:
        raw = path.read_bytes()
        if len(raw) > MAX_REPORT_BYTES:
            raise DiscoveryError("receipt size limit exceeded")
        result = json.loads(
            raw.decode("utf-8", errors="strict"),
            parse_constant=_reject_nonfinite_json,
            object_pairs_hook=_closed_json_pairs,
        )
    except (UnicodeError, ValueError, RecursionError):
        raise DiscoveryError("invalid receipt JSON") from None
    if type(result) is not dict:
        raise DiscoveryError("receipt must be one closed JSON object")
    return result


def verify_reports(tests: list[unittest.TestCase], reports: list[dict]) -> dict:
    """Fail closed unless exactly the canonical discovered suite ran once."""
    ids = [test.id() for test in tests]
    by_test_id = assignments(ids)
    fingerprint = inventory_digest(ids)
    if len(reports) != SHARDS:
        raise DiscoveryError("missing/extra shard reports")
    visited: set[int] = set()
    union: set[str] = set()
    skipped: list[str] = []
    times: dict[str, float] = {}
    for report in reports:
        if type(report) is not dict or report.keys() != _REPORT_FIELDS:
            raise DiscoveryError("malformed or extended shard report")
        if type(report.get("schema_version")) is not int or report["schema_version"] != 1:
            raise DiscoveryError("unsupported shard receipt schema")
        if any(type(report.get(key)) is not int or report[key] < 0
               for key in _REPORT_COUNTS):
            raise DiscoveryError("invalid receipt count or shard identity")
        shard = report["shard"]
        if shard not in range(SHARDS) or shard in visited:
            raise DiscoveryError("duplicated/invalid shard identity")
        visited.add(shard)
        expected = [x for x in ids if by_test_id[x] == shard]
        actual = report.get("selected_ids")
        if type(actual) is not list or actual != expected:
            raise DiscoveryError(f"shard {shard} did not execute its exact assigned tests")
        if len(actual) != len(set(actual)) or union.intersection(actual):
            raise DiscoveryError("duplicate test execution across shards")
        union.update(actual)
        if report.get("inventory_digest") != fingerprint or report.get("tests_discovered") != len(ids):
            raise DiscoveryError("test discovery fingerprint differs between workers")
        if report.get("shards") != SHARDS or report.get("selected_count") != len(expected):
            raise DiscoveryError("unexpected shard shape")
        if (
            report.get("tests_run") != len(expected)
            or report.get("successful") is not True
            or report.get("failures") != 0
            or report.get("errors") != 0
            or report.get("unexpected_successes") != 0
        ):
            raise DiscoveryError("a shard did not finish successfully")
        current_skips = report.get("skipped_ids")
        if (
            type(current_skips) is not list
            or len(current_skips) != report.get("skipped")
            or len(current_skips) != len(set(current_skips))
        ):
            raise DiscoveryError("invalid skip evidence")
        per_test_seconds = report.get("individual_test_seconds")
        if type(per_test_seconds) is not dict or set(per_test_seconds) != set(expected):
            raise DiscoveryError("missing or extra per-test timing evidence")
        if any(
            type(duration) not in (int, float)
            or not math.isfinite(duration)
            or not 0 <= duration < 86_400
            for duration in per_test_seconds.values()
        ):
            raise DiscoveryError("invalid per-test timing evidence")
        if any(x not in actual for x in current_skips) or unexpected_skip_ids(current_skips):
            raise DiscoveryError("unreviewed skip in shard evidence")
        if report.get("unexpected_skip_ids") != []:
            raise DiscoveryError("unreviewed skip evidence")
        skipped.extend(current_skips)
        elapsed = report.get("wall_seconds")
        if (
            type(elapsed) not in (int, float)
            or not math.isfinite(elapsed)
            or not 0 <= elapsed < 86_400
        ):
            raise DiscoveryError("invalid wall-clock evidence")
        times[str(shard)] = elapsed
    if union != set(ids) or visited != set(range(SHARDS)):
        raise DiscoveryError("some tests or shards were not executed")
    return {
        "status": "COMPLETE",
        "shards": SHARDS,
        "executed_unique_tests": len(ids),
        "inventory_digest": fingerprint,
        "skipped": len(skipped),
        "skipped_ids": sorted(skipped),
        "elapsed_seconds_per_shard": times,
    }


class TimingResult(unittest.TextTestResult):
    def __init__(self, stream, descriptions, verbosity):
        super().__init__(stream, descriptions, verbosity)
        self.timings: dict[str, float] = {}
        self._started: dict[str, float] = {}

    def startTest(self, test):
        self._started[test.id()] = time.monotonic()
        super().startTest(test)

    def stopTest(self, test):
        started = self._started.pop(test.id(), None)
        if started is not None:
            elapsed = round(time.monotonic() - started, 6)
            self.timings[test.id()] = elapsed
            # Live Actions text log is a diagnostic stream, not test authority.
            # The final structured evidence remains exhaustive and required.
            self.stream.writeln(f"CI_TEST_SECONDS {test.id()} {elapsed:.3f}")
            self.stream.flush()
        super().stopTest(test)


def unexpected_skip_ids(skipped_ids: list[str]) -> list[str]:
    return sorted(set(skipped_ids) - KNOWN_CI_SKIP_IDS)


def exit_code(result: unittest.TestResult, expected: int) -> int:
    return 0 if result.wasSuccessful() and result.testsRun == expected else 1


def run(tests: list[unittest.TestCase], shard: int, report_path: str | None) -> int:
    if not (0 <= shard < SHARDS):
        raise DiscoveryError("shard index out of range")
    identifiers = [test.id() for test in tests]
    mapping = assignments(identifiers)
    selected = [test for test in tests if mapping[test.id()] == shard]
    if not selected:
        raise DiscoveryError("empty selected shard")
    start = time.monotonic()
    runner = unittest.TextTestRunner(verbosity=2, resultclass=TimingResult)
    result = runner.run(unittest.TestSuite(selected))
    wall_seconds = round(time.monotonic() - start, 6)
    skipped_ids = sorted(test.id() for test, _reason in result.skipped)
    unexpected_skips = unexpected_skip_ids(skipped_ids)
    success = exit_code(result, len(selected)) == 0 and not unexpected_skips
    if unexpected_skips:
        print("UNREVIEWED_SKIPS: " + ", ".join(unexpected_skips), file=sys.stderr)
    report = {
        "schema_version": 1,
        "shard": shard,
        "shards": SHARDS,
        "inventory_digest": inventory_digest(identifiers),
        "tests_discovered": len(identifiers),
        "selected_count": len(selected),
        "selected_ids": [test.id() for test in selected],
        "tests_run": result.testsRun,
        "skipped": len(result.skipped),
        "skipped_ids": skipped_ids,
        "unexpected_skip_ids": unexpected_skips,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "unexpected_successes": len(result.unexpectedSuccesses),
        "successful": success,
        "wall_seconds": wall_seconds,
        "individual_test_seconds": result.timings,
    }
    if report_path is not None:
        dest = Path(report_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(
        f"CONTRACT_SHARD={shard}/{SHARDS} discovered={len(identifiers)} "
        f"selected={len(selected)} executed={result.testsRun} skipped={len(result.skipped)} "
        f"elapsed={wall_seconds}s success={success} digest={report['inventory_digest']}",
        flush=True,
    )
    return 0 if success else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="operation", required=True)
    check = modes.add_parser("verify")
    check.add_argument("--expect-count", type=int, default=None)
    action = modes.add_parser("run")
    action.add_argument("--shard", type=int, required=True)
    action.add_argument("--report", default=None)
    reconcile = modes.add_parser("reconcile")
    reconcile.add_argument("--reports", required=True)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        tests = discover()
        if args.operation == "verify":
            result = plan(tests)
            if args.expect_count is not None and result["tests_discovered"] != args.expect_count:
                raise DiscoveryError("baseline suite count mismatch")
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0
        if args.operation == "reconcile":
            report_files = sorted(Path(args.reports).glob("**/contract-shard-*.json"))
            if len(report_files) != SHARDS:
                raise DiscoveryError("missing/extra downloaded CI shard reports")
            reports = [read_report(path) for path in report_files]
            print(json.dumps(verify_reports(tests, reports), indent=2, sort_keys=True))
            return 0
        return run(tests, args.shard, args.report)
    except (DiscoveryError, OSError, ValueError) as exc:
        print(f"CONTRACT_SHARD_FAIL_CLOSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
