"""Fixed runtime harness for trusted dataset validator plugins.

This file is intentionally self-contained.  Skill Builder copies it verbatim
to ``scripts/validate_output.py`` beside ``dataset_validator.py``.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any


PLUGIN_API_VERSION = "creator-dataset-validator-v1"
REPORT_SCHEMA = "creator-validator-report-v1"
SELF_TEST_SCHEMA = "creator-validator-self-test-v2"
OUTCOMES = {"valid", "repairable", "fatal"}
SEVERITIES = {"repairable", "fatal"}
CODE_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
SELF_TEST_REQUIRED_COVERAGE = {"valid", "malformed", "task_specific"}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _issue(record_index: int | None, code: str, message: str) -> dict[str, Any]:
    return {
        "record_index": record_index,
        "path": "$",
        "code": code,
        "severity": "fatal",
        "message": message,
    }


def _issue_sort_key(issue: dict[str, Any]) -> tuple[Any, ...]:
    index = issue.get("record_index")
    return (
        index is not None,
        -1 if index is None else index,
        issue.get("path", ""),
        issue.get("code", ""),
        issue.get("severity", ""),
        issue.get("message", ""),
    )


def _failure_report(code: str, message: str) -> dict[str, Any]:
    return {
        "schema_version": REPORT_SCHEMA,
        "valid": False,
        "fatal": True,
        "counts": None,
        "issues": [_issue(None, code, message)],
    }


def validate_plugin_result(result: Any) -> list[str]:
    """Validate the exact return contract without changing the result."""
    errors: list[str] = []
    if not isinstance(result, dict) or set(result) != {"counts", "issues"}:
        return ["Plugin validate() result must contain exactly counts and issues"]
    counts = result.get("counts")
    if not isinstance(counts, dict) or set(counts) != {
        "expected_records", "parsed_records", "valid_records"
    }:
        errors.append("Plugin counts must contain exactly expected_records, parsed_records, valid_records")
        counts = None
    if isinstance(counts, dict):
        values = {name: counts.get(name) for name in ("expected_records", "parsed_records", "valid_records")}
        for name, value in values.items():
            if not _is_int(value) or value < 0:
                errors.append(f"Plugin counts.{name} must be a non-negative integer")
        if not errors:
            if values["valid_records"] > min(values["expected_records"], values["parsed_records"]):
                errors.append("Plugin valid_records cannot exceed expected_records or parsed_records")
    issues = result.get("issues")
    if not isinstance(issues, list):
        errors.append("Plugin issues must be an array")
        issues = []
    identities: set[tuple[Any, ...]] = set()
    for position, issue in enumerate(issues):
        if not isinstance(issue, dict) or set(issue) != {
            "record_index", "path", "code", "severity", "message"
        }:
            errors.append(f"Plugin issue {position} has an invalid exact field set")
            continue
        index = issue.get("record_index")
        if index is not None and (not _is_int(index) or index < 0):
            errors.append(f"Plugin issue {position}.record_index must be null or a non-negative integer")
        if not isinstance(issue.get("path"), str) or not issue.get("path", "").strip():
            errors.append(f"Plugin issue {position}.path must be a non-empty string")
        code = issue.get("code")
        if not isinstance(code, str) or not CODE_PATTERN.fullmatch(code):
            errors.append(f"Plugin issue {position}.code has invalid format")
        if issue.get("severity") not in SEVERITIES:
            errors.append(f"Plugin issue {position}.severity must be repairable or fatal")
        if not isinstance(issue.get("message"), str) or not issue.get("message", "").strip():
            errors.append(f"Plugin issue {position}.message must be a non-empty string")
        # Only validated scalar fields may participate in the identity set.
        # Malformed values (for example a list used as ``code``) must produce a
        # normal contract error, not an internal ``unhashable`` exception.
        identity = (index, issue.get("path"), code)
        try:
            duplicate = identity in identities
        except TypeError:
            duplicate = False
        if duplicate:
            errors.append(f"Plugin issue {position} duplicates issue identity {identity!r}")
        try:
            identities.add(identity)
        except TypeError:
            pass
    if isinstance(counts, dict) and not errors:
        expected = counts["expected_records"]
        parsed = counts["parsed_records"]
        upper_bound = max(expected, parsed)
        for position, issue in enumerate(issues):
            index = issue.get("record_index")
            if index is not None and index >= upper_bound:
                errors.append(f"Plugin issue {position}.record_index is outside the logical record range")
        if not issues and not (
            expected == parsed == counts["valid_records"]
        ):
            errors.append("Plugin counts must be equal when there are no issues")
    return errors


def outcome_from_plugin_result(result: dict[str, Any]) -> str:
    issues = result.get("issues", [])
    if any(issue.get("severity") == "fatal" for issue in issues):
        return "fatal"
    return "repairable" if issues else "valid"


def _load_plugin(plugin_path: Path) -> Any:
    if plugin_path.is_symlink() or not plugin_path.is_file():
        raise ValueError("dataset_validator.py must be a regular file")
    spec = importlib.util.spec_from_file_location("creator_dataset_validator", plugin_path)
    if spec is None or spec.loader is None:
        raise ValueError("cannot construct Plugin import spec")
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def _capture_call(call: Any) -> tuple[Any, str, str, BaseException | None]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    result: Any = None
    error: BaseException | None = None
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = call()
    except BaseException as exc:  # trusted plugin boundary: convert to contract failure
        error = exc
    return result, stdout.getvalue(), stderr.getvalue(), error


def _validate_self_test_report(report: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(report, dict) or set(report) != {
        "schema_version", "api_version", "valid", "covered_cases", "case_results", "errors"
    }:
        return ["self_test() must return the exact creator-validator-self-test-v2 field set"]
    if report.get("schema_version") != SELF_TEST_SCHEMA:
        errors.append(f"self-test schema_version must be {SELF_TEST_SCHEMA}")
    if report.get("api_version") != PLUGIN_API_VERSION:
        errors.append(f"self-test api_version must be {PLUGIN_API_VERSION}")
    covered = report.get("covered_cases")
    if not isinstance(covered, list) or not all(isinstance(item, str) and item for item in covered):
        errors.append("self-test covered_cases must be non-empty strings")
        covered = []
    if covered != sorted(set(covered)):
        errors.append("self-test covered_cases must be unique and sorted")
    case_results = report.get("case_results")
    if not isinstance(case_results, list):
        errors.append("self-test case_results must be an array")
        case_results = []
    case_ids: set[str] = set()
    union: set[str] = set()
    observed_outcomes: set[str] = set()
    for position, item in enumerate(case_results):
        required = {
            "case_id", "coverage", "expected_outcome", "actual_outcome",
            "expected_issue_codes", "actual_issue_codes", "passed",
        }
        if not isinstance(item, dict) or set(item) != required:
            errors.append(f"self-test case {position} has an invalid exact field set")
            continue
        case_id = item.get("case_id")
        valid_case_id = isinstance(case_id, str) and bool(case_id.strip())
        if not valid_case_id or case_id in case_ids:
            errors.append(f"self-test case {position}.case_id must be unique and non-empty")
        if valid_case_id:
            case_ids.add(case_id)
        coverage = item.get("coverage")
        if not isinstance(coverage, list) or not coverage or not all(isinstance(tag, str) and tag for tag in coverage):
            errors.append(f"self-test case {position}.coverage must be a non-empty string array")
            coverage = []
        if coverage != sorted(set(coverage)):
            errors.append(f"self-test case {position}.coverage must be unique and sorted")
        union.update(coverage)
        expected = item.get("expected_outcome")
        actual = item.get("actual_outcome")
        if expected not in OUTCOMES or actual not in OUTCOMES:
            errors.append(f"self-test case {position} has an invalid outcome")
        # Coverage is about outcomes actually observed by the Plugin, not
        # merely the expectations it declared.
        if actual in OUTCOMES:
            observed_outcomes.add(actual)
        expected_codes = item.get("expected_issue_codes")
        actual_codes = item.get("actual_issue_codes")
        for label, codes in (("expected", expected_codes), ("actual", actual_codes)):
            if not isinstance(codes, list) or not all(isinstance(code, str) and CODE_PATTERN.fullmatch(code) for code in codes):
                errors.append(f"self-test case {position}.{label}_issue_codes is invalid")
            elif codes != sorted(set(codes)):
                errors.append(f"self-test case {position}.{label}_issue_codes must be unique and sorted")
        expected_passed = expected == actual and expected_codes == actual_codes
        if item.get("passed") is not expected_passed:
            errors.append(f"self-test case {position}.passed does not match actual comparison")
    if case_ids and sorted(case_ids) != [item.get("case_id") for item in case_results if isinstance(item, dict)]:
        errors.append("self-test case_results must be sorted by case_id")
    if covered != sorted(union):
        errors.append("self-test covered_cases must equal the case coverage union")
    if not SELF_TEST_REQUIRED_COVERAGE.issubset(set(covered)):
        errors.append("self-test must cover valid, malformed, and task_specific")
    if not {"valid", "repairable", "fatal"}.issubset(observed_outcomes):
        errors.append("self-test must exercise valid, repairable, and fatal outcomes")
    report_errors = report.get("errors")
    if not isinstance(report_errors, list) or not all(isinstance(item, str) and item for item in report_errors):
        errors.append("self-test errors must be an array of non-empty strings")
    if report.get("valid") is not (not errors and all(item.get("passed") is True for item in case_results if isinstance(item, dict)) and not report_errors):
        errors.append("self-test valid does not match its case results and errors")
    return errors


def _invalid_self_test(message: str) -> dict[str, Any]:
    return {
        "schema_version": SELF_TEST_SCHEMA,
        "api_version": PLUGIN_API_VERSION,
        "valid": False,
        "covered_cases": [],
        "case_results": [],
        "errors": [message],
    }


def run_plugin_self_test(plugin_path: Path) -> tuple[dict[str, Any], int]:
    try:
        module, stdout, stderr, error = _capture_call(lambda: _load_plugin(plugin_path))
    except Exception as exc:
        return _invalid_self_test(f"plugin_contract_error: {type(exc).__name__}"), 2
    if error is not None:
        return _invalid_self_test(f"plugin_contract_error: import raised {type(error).__name__}"), 2
    if stdout or stderr:
        return _invalid_self_test("plugin_contract_error: import emitted stdout or stderr"), 2
    if (
        getattr(module, "VALIDATOR_API_VERSION", None) != PLUGIN_API_VERSION
        or not callable(getattr(module, "validate", None))
        or not callable(getattr(module, "self_test", None))
    ):
        return _invalid_self_test("plugin_contract_error: API version, validate(), or self_test() is missing"), 2
    report, stdout, stderr, error = _capture_call(module.self_test)
    if error is not None:
        return _invalid_self_test(f"plugin_contract_error: self_test raised {type(error).__name__}"), 2
    if stdout or stderr:
        return _invalid_self_test("plugin_contract_error: self_test emitted stdout or stderr"), 2
    errors = _validate_self_test_report(report)
    if errors:
        # Never echo a malformed Plugin object as a supposedly valid
        # self-test-v2 document.  The CLI failure path itself has a stable,
        # exact schema so callers can safely parse it.
        return _invalid_self_test("; ".join(errors)), 2
    if report.get("valid") is not True:
        return _invalid_self_test("plugin_contract_error: self_test reported valid=false"), 2
    return report, 0


def run_plugin_validation(plugin_path: Path, input_path: Path, predictions_path: Path) -> tuple[dict[str, Any], int]:
    if any(path.is_symlink() or not path.is_file() for path in (input_path, predictions_path)):
        return _failure_report("harness_invocation_error", "input and predictions must be regular files"), 2
    if input_path.resolve() == predictions_path.resolve():
        return _failure_report("harness_invocation_error", "input and predictions must be different files"), 2
    try:
        before_input = input_path.read_bytes()
        before_predictions = predictions_path.read_bytes()
    except OSError:
        return _failure_report("harness_invocation_error", "input or predictions could not be read"), 2
    module, stdout, stderr, error = _capture_call(lambda: _load_plugin(plugin_path))
    if error is not None or stdout or stderr:
        return _failure_report("plugin_contract_error", "Plugin import failed or emitted output"), 2
    if getattr(module, "VALIDATOR_API_VERSION", None) != PLUGIN_API_VERSION or not callable(getattr(module, "validate", None)):
        return _failure_report("plugin_contract_error", "Plugin API version or validate() is missing"), 2
    result, stdout, stderr, error = _capture_call(lambda: module.validate(input_path, predictions_path))
    for path, before, label in (
        (input_path, before_input, "input"),
        (predictions_path, before_predictions, "predictions"),
    ):
        post_call_error = _post_call_file_error(path, before, label)
        if post_call_error is not None:
            return _failure_report("plugin_contract_error", post_call_error), 2
    if error is not None or stdout or stderr:
        return _failure_report("plugin_contract_error", "Plugin validate() failed or emitted output"), 2
    errors = validate_plugin_result(result)
    if errors:
        return _failure_report("plugin_contract_error", "; ".join(errors)), 2
    issues = sorted(result["issues"], key=_issue_sort_key)
    fatal = any(issue["severity"] == "fatal" for issue in issues)
    report = {
        "schema_version": REPORT_SCHEMA,
        "valid": not issues,
        "fatal": fatal,
        "counts": result["counts"],
        "issues": issues,
    }
    return report, 2 if fatal else (1 if issues else 0)


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _post_call_file_error(path: Path, before: bytes, label: str) -> str | None:
    """Return a contract error if a protected file changed during Plugin execution.

    This is deliberately a post-condition check.  It establishes that the
    files are still usable, regular, non-symlink files with identical bytes;
    it does not claim that a trusted Plugin could not have written and then
    restored identical contents.
    """
    try:
        if not path.exists():
            return f"Plugin removed {label}"
        if not path.is_file():
            return f"Plugin changed {label} into a non-file"
        if path.is_symlink():
            return f"Plugin replaced {label} with a symbolic link"
        if path.read_bytes() != before:
            return f"Plugin modified {label}"
    except OSError:
        return f"Plugin made {label} inaccessible"
    return None


def _force_utf8_streams() -> None:
    """Round 4.3.3.3.2 §4: harnesses run as bare workspace files with no
    package context, so the strict-UTF-8 policy is inlined here (identical to
    annotation_common.configure_utf8_stdio)."""
    import sys

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="strict")
            except (OSError, ValueError):
                pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the fixed dataset-validator Harness")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--input", type=Path)
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    _force_utf8_streams()
    script = Path(__file__).resolve()
    plugin = script.with_name("dataset_validator.py")
    if args.self_test:
        if any(value is not None for value in (args.input, args.predictions, args.report)):
            report = _invalid_self_test("plugin_contract_error: --self-test cannot be combined with runtime arguments")
            print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
            return 2
        report, code = run_plugin_self_test(plugin)
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
        return code
    if args.input is None or args.predictions is None or args.report is None:
        return 2
    # Check the caller-supplied input identities before resolving them.  A
    # symlink must not be able to become invisible merely because resolve()
    # points at its target.
    try:
        if args.input.is_symlink() or args.predictions.is_symlink():
            print("validator_harness_error: input_or_predictions_symlink", file=sys.stderr)
            return 2
        if not args.input.is_file() or not args.predictions.is_file():
            print("validator_harness_error: input_or_predictions_not_regular_file", file=sys.stderr)
            return 2
        report_path = args.report.resolve()
        input_path = args.input.resolve()
        predictions_path = args.predictions.resolve()
    except OSError:
        print("validator_harness_error: invalid_path", file=sys.stderr)
        return 2
    if report_path in {input_path, predictions_path}:
        # Never write a failure report over one of the protected input files.
        print("validator_harness_error: report_path_conflict", file=sys.stderr)
        return 2
    report, code = run_plugin_validation(plugin, args.input, args.predictions)
    try:
        _write_json(args.report, report)
    except Exception:
        # Runtime report failure is an infrastructure error.  Keep the CLI
        # output stable and avoid exposing a Python traceback to the Runner.
        print("validator_harness_error: report_write_failed", file=sys.stderr)
        return 2
    return code


if __name__ == "__main__":
    raise SystemExit(main())
