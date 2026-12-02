"""Fixed Harness for trusted dataset-specific Evaluator Plugins.

The Harness owns the Plugin boundary and the ``creator-evaluation-v1``
workflow envelope.  Dataset-specific scoring remains entirely inside the
registered Plugin.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Callable


PLUGIN_API_VERSION = "creator-dataset-evaluator-v1"
PLUGIN_RESULT_SCHEMA = "creator-dataset-evaluator-result-v1"
SELF_TEST_SCHEMA = "creator-evaluator-self-test-v2"
REPORT_SCHEMA = "creator-evaluation-v1"
CODE_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
DIFFERENCE_ID = re.compile(r"^difference-[0-9]{6}$")
DIFFERENCE_CATEGORIES = (
    "same_boundary_different_label",
    "gold_only",
    "prediction_only",
)
REQUIRED_COVERAGE = {
    "perfect", "partial", "empty_semantic_prediction", "task_specific",
}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _canonical(value: Any) -> Any:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite floating point value")
        rounded = round(value, 12)
        return 0.0 if rounded == 0 else rounded
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    if isinstance(value, dict):
        return {key: _canonical(value[key]) for key in sorted(value)}
    return value


def _issue(record_index: int | None, path: str, code: str, message: str) -> dict[str, Any]:
    return {
        "record_index": record_index,
        "path": path,
        "code": code,
        "message": message,
    }


def _metric_identity(name: str = "unavailable") -> dict[str, Any]:
    return {"name": name, "higher_is_better": True}


def _failure_report(
    message: str,
    *,
    skill_version: str,
    workflow_counts: dict[str, int],
    metric_name: str = "unavailable",
    code: str = "evaluator_contract_error",
) -> dict[str, Any]:
    return {
        "schema_version": REPORT_SCHEMA,
        "partition": "validation",
        "skill_version": skill_version,
        "valid_run": False,
        "expected_records": workflow_counts["expected_records"],
        "predicted_records": workflow_counts["predicted_records"],
        "valid_records": workflow_counts["valid_records"],
        "validator_passed": True,
        "scored_after_validator": True,
        "predictions_frozen": True,
        "primary_metric": {
            "name": metric_name,
            "value": None,
            "higher_is_better": True,
        },
        "metrics": {metric_name: None},
        "counts": {},
        "per_label_metrics": {},
        "task_metrics": {},
        "error_counts": {},
        "semantic_errors": [],
        "issues": [_issue(None, "$", code, message)],
    }


def _capture_call(call: Callable[[], Any]) -> tuple[Any, str, str, BaseException | None]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    result: Any = None
    error: BaseException | None = None
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = call()
    except BaseException as exc:  # trusted Plugin boundary
        error = exc
    return result, stdout.getvalue(), stderr.getvalue(), error


def _load_plugin(plugin_path: Path) -> Any:
    if plugin_path.is_symlink() or not plugin_path.is_file():
        raise ValueError("dataset_evaluator.py must be a regular file")
    spec = importlib.util.spec_from_file_location("creator_dataset_evaluator", plugin_path)
    if spec is None or spec.loader is None:
        raise ValueError("cannot construct Evaluator Plugin import spec")
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def _validate_json_tree(value: Any, field: str, errors: list[str]) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            errors.append(f"{field} contains a non-finite float")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_json_tree(item, f"{field}[{index}]", errors)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                errors.append(f"{field} contains a non-string object key")
                continue
            _validate_json_tree(item, f"{field}.{key}", errors)
        return
    errors.append(f"{field} contains a non-JSON value")


def _difference_sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
    """Round 4.3.3.1 authority boundary.

    The Harness owns ONLY the ``record_index → category_order`` prefix.
    Unit ordering inside ``gold_units``/``prediction_units`` belongs to the
    Dataset Evaluator and must never influence Harness acceptance or be
    reordered by the Harness.
    """
    return (
        item["record_index"],
        DIFFERENCE_CATEGORIES.index(item["category"]),
    )


def validate_plugin_result(result: Any) -> list[str]:
    errors: list[str] = []
    required = {
        "schema_version", "expected_records", "predicted_records", "valid_records",
        "primary_metric", "metrics", "counts", "per_label_metrics", "task_metrics",
        "error_counts", "differences", "issues",
    }
    if not isinstance(result, dict) or set(result) != required:
        return ["Evaluator result has an invalid exact field set"]
    if result.get("schema_version") != PLUGIN_RESULT_SCHEMA:
        errors.append(f"Evaluator result schema_version must be {PLUGIN_RESULT_SCHEMA}")
    for field in ("expected_records", "predicted_records", "valid_records"):
        value = result.get(field)
        if not _is_int(value) or value < 0:
            errors.append(f"Evaluator result {field} must be a non-negative integer")
    metric = result.get("primary_metric")
    if not isinstance(metric, dict) or set(metric) != {"name", "value", "higher_is_better"}:
        errors.append("Evaluator primary_metric has an invalid exact field set")
        metric = {}
    name = metric.get("name")
    if not isinstance(name, str) or not name.strip() or not CODE_PATTERN.fullmatch(name):
        errors.append("Evaluator primary_metric.name must be a stable ASCII identifier")
    if metric.get("higher_is_better") is not True:
        errors.append("Evaluator primary_metric.higher_is_better must be true")
    for field in ("metrics", "counts", "per_label_metrics", "task_metrics", "error_counts"):
        if not isinstance(result.get(field), dict):
            errors.append(f"Evaluator {field} must be an object")
        else:
            _validate_json_tree(result[field], field, errors)
    issues = result.get("issues")
    if not isinstance(issues, list):
        errors.append("Evaluator issues must be an array")
        issues = []
    issue_ids: set[tuple[Any, Any, Any]] = set()
    for position, issue in enumerate(issues):
        if not isinstance(issue, dict) or set(issue) != {"record_index", "path", "code", "message"}:
            errors.append(f"Evaluator issue {position} has an invalid exact field set")
            continue
        index = issue.get("record_index")
        if index is not None and (not _is_int(index) or index < 0):
            errors.append(f"Evaluator issue {position}.record_index is invalid")
        if not isinstance(issue.get("path"), str) or not issue["path"].strip():
            errors.append(f"Evaluator issue {position}.path must be non-empty")
        code = issue.get("code")
        if not isinstance(code, str) or not CODE_PATTERN.fullmatch(code):
            errors.append(f"Evaluator issue {position}.code is invalid")
        if not isinstance(issue.get("message"), str) or not issue["message"].strip():
            errors.append(f"Evaluator issue {position}.message must be non-empty")
        identity = (index, issue.get("path"), code)
        try:
            if identity in issue_ids:
                errors.append(f"Evaluator issue {position} duplicates its issue identity")
            issue_ids.add(identity)
        except TypeError:
            pass
    differences = result.get("differences")
    if not isinstance(differences, list):
        errors.append("Evaluator differences must be an array")
        differences = []
    validated_differences: list[dict[str, Any]] = []
    for position, item in enumerate(differences):
        required_difference = {
            "difference_id", "record_index", "sample_id", "category",
            "gold_units", "prediction_units",
        }
        if not isinstance(item, dict) or set(item) != required_difference:
            errors.append(f"Evaluator difference {position} has an invalid exact field set")
            continue
        if item.get("difference_id") != f"difference-{position + 1:06d}":
            errors.append(f"Evaluator difference {position} has a non-canonical difference_id")
        if not DIFFERENCE_ID.fullmatch(str(item.get("difference_id", ""))):
            errors.append(f"Evaluator difference {position}.difference_id is invalid")
        index = item.get("record_index")
        if not _is_int(index) or index < 0:
            errors.append(f"Evaluator difference {position}.record_index is invalid")
        elif _is_int(result.get("expected_records")) and index >= result["expected_records"]:
            errors.append(f"Evaluator difference {position}.record_index is out of range")
        sample_id = item.get("sample_id")
        if sample_id is not None and (not isinstance(sample_id, str) or not sample_id.strip()):
            errors.append(f"Evaluator difference {position}.sample_id is invalid")
        if item.get("category") not in DIFFERENCE_CATEGORIES:
            errors.append(f"Evaluator difference {position}.category is invalid")
        for field in ("gold_units", "prediction_units"):
            units = item.get(field)
            if not isinstance(units, list) or not all(isinstance(unit, dict) for unit in units):
                errors.append(f"Evaluator difference {position}.{field} must be an array of objects")
        if item.get("gold_units") == [] and item.get("prediction_units") == []:
            errors.append(f"Evaluator difference {position} must contain at least one unit")
        _validate_json_tree(item, f"differences[{position}]", errors)
        validated_differences.append(item)
    if validated_differences and validated_differences != sorted(validated_differences, key=_difference_sort_key):
        errors.append("Evaluator differences must be non-decreasing on the record_index → category_order prefix")
    expected_error_counts = {category: 0 for category in DIFFERENCE_CATEGORIES}
    records_with_errors: set[int] = set()
    for item in validated_differences:
        category = item.get("category")
        if category in expected_error_counts:
            expected_error_counts[category] += 1
        if _is_int(item.get("record_index")):
            records_with_errors.add(item["record_index"])
    expected_error_counts["records_with_errors"] = len(records_with_errors)
    if result.get("error_counts") != expected_error_counts:
        errors.append("Evaluator error_counts do not match deterministic differences")
    if isinstance(name, str) and isinstance(result.get("metrics"), dict):
        if name not in result["metrics"] or result["metrics"].get(name) != metric.get("value"):
            errors.append("Evaluator metrics must contain the primary metric with the same value")
    if issues:
        if metric.get("value") is not None:
            errors.append("Evaluator result with issues must use primary_metric.value=null")
    else:
        value = metric.get("value")
        if not _finite_number(value) or not 0 <= float(value) <= 1:
            errors.append("Issue-free Evaluator result requires a primary metric in [0, 1]")
        if all(_is_int(result.get(field)) for field in ("expected_records", "predicted_records", "valid_records")):
            if not (result["expected_records"] == result["predicted_records"] == result["valid_records"]):
                errors.append("Issue-free Evaluator result requires equal record counts")
        if _finite_number(value):
            if float(value) < 1.0 and not differences:
                errors.append("A primary metric below 1 requires deterministic differences")
            if float(value) == 1.0 and differences:
                errors.append("A perfect primary metric cannot contain deterministic differences")
    return errors


def validate_self_test_report(report: Any) -> list[str]:
    errors: list[str] = []
    required = {
        "schema_version", "api_version", "valid", "primary_metric",
        "covered_cases", "case_results", "errors",
    }
    if not isinstance(report, dict) or set(report) != required:
        return ["Evaluator self_test() has an invalid exact field set"]
    if report.get("schema_version") != SELF_TEST_SCHEMA:
        errors.append(f"Evaluator self-test schema_version must be {SELF_TEST_SCHEMA}")
    if report.get("api_version") != PLUGIN_API_VERSION:
        errors.append(f"Evaluator self-test api_version must be {PLUGIN_API_VERSION}")
    identity = report.get("primary_metric")
    if not isinstance(identity, dict) or set(identity) != {"name", "higher_is_better"}:
        errors.append("Evaluator self-test primary_metric is invalid")
    else:
        if not isinstance(identity.get("name"), str) or not CODE_PATTERN.fullmatch(identity["name"]):
            errors.append("Evaluator self-test metric name is invalid")
        if identity.get("higher_is_better") is not True:
            errors.append("Evaluator self-test metric must be higher-is-better")
    covered = report.get("covered_cases")
    if not isinstance(covered, list) or not all(isinstance(item, str) and item for item in covered):
        errors.append("Evaluator self-test covered_cases is invalid")
        covered = []
    elif covered != sorted(set(covered)):
        errors.append("Evaluator self-test covered_cases must be unique and sorted")
    cases = report.get("case_results")
    if not isinstance(cases, list):
        errors.append("Evaluator self-test case_results must be an array")
        cases = []
    case_ids: list[str] = []
    union: set[str] = set()
    for position, case in enumerate(cases):
        required_case = {
            "case_id", "coverage", "expected_primary_value", "actual_primary_value",
            "expected_counts", "actual_counts", "expected_difference_count",
            "actual_difference_count", "passed",
        }
        if not isinstance(case, dict) or set(case) != required_case:
            errors.append(f"Evaluator self-test case {position} has an invalid exact field set")
            continue
        case_id = case.get("case_id")
        if not isinstance(case_id, str) or not case_id.strip() or case_id in case_ids:
            errors.append(f"Evaluator self-test case {position}.case_id is invalid")
        else:
            case_ids.append(case_id)
        coverage = case.get("coverage")
        if not isinstance(coverage, list) or not coverage or not all(isinstance(item, str) and item for item in coverage):
            errors.append(f"Evaluator self-test case {position}.coverage is invalid")
            coverage = []
        elif coverage != sorted(set(coverage)):
            errors.append(f"Evaluator self-test case {position}.coverage must be unique and sorted")
        union.update(coverage)
        for field in ("expected_primary_value", "actual_primary_value"):
            value = case.get(field)
            if not _finite_number(value) or not 0 <= float(value) <= 1:
                errors.append(f"Evaluator self-test case {position}.{field} is invalid")
        for field in ("expected_counts", "actual_counts"):
            counts = case.get(field)
            if not isinstance(counts, dict) or not all(
                isinstance(key, str) and _is_int(value) and value >= 0
                for key, value in counts.items()
            ):
                errors.append(f"Evaluator self-test case {position}.{field} is invalid")
        for field in ("expected_difference_count", "actual_difference_count"):
            if not _is_int(case.get(field)) or case[field] < 0:
                errors.append(f"Evaluator self-test case {position}.{field} is invalid")
        expected_passed = (
            case.get("expected_primary_value") == case.get("actual_primary_value")
            and case.get("expected_counts") == case.get("actual_counts")
            and case.get("expected_difference_count") == case.get("actual_difference_count")
        )
        if case.get("passed") is not expected_passed:
            errors.append(f"Evaluator self-test case {position}.passed is inconsistent")
    if case_ids != sorted(case_ids):
        errors.append("Evaluator self-test case_results must be sorted by case_id")
    if covered != sorted(union):
        errors.append("Evaluator self-test covered_cases must equal the case coverage union")
    if not REQUIRED_COVERAGE.issubset(set(covered)):
        errors.append("Evaluator self-test is missing required coverage")
    by_coverage = {
        tag: [case for case in cases if isinstance(case, dict) and tag in case.get("coverage", [])]
        for tag in ("perfect", "partial", "empty_semantic_prediction")
    }
    if not any(case.get("actual_primary_value") == 1.0 for case in by_coverage["perfect"]):
        errors.append("Evaluator self-test perfect case must score 1.0")
    if not any(
        _finite_number(case.get("actual_primary_value")) and 0 < float(case["actual_primary_value"]) < 1
        for case in by_coverage["partial"]
    ):
        errors.append("Evaluator self-test partial case must score strictly between 0 and 1")
    if not any(case.get("actual_primary_value") == 0.0 for case in by_coverage["empty_semantic_prediction"]):
        errors.append("Evaluator self-test empty semantic prediction must score 0.0")
    report_errors = report.get("errors")
    if not isinstance(report_errors, list) or not all(isinstance(item, str) and item for item in report_errors):
        errors.append("Evaluator self-test errors must be an array of non-empty strings")
        report_errors = []
    expected_valid = not errors and not report_errors and all(
        case.get("passed") is True for case in cases if isinstance(case, dict)
    )
    if report.get("valid") is not expected_valid:
        errors.append("Evaluator self-test valid is inconsistent")
    return errors


def _invalid_self_test(message: str) -> dict[str, Any]:
    return {
        "schema_version": SELF_TEST_SCHEMA,
        "api_version": PLUGIN_API_VERSION,
        "valid": False,
        "primary_metric": _metric_identity(),
        "covered_cases": [],
        "case_results": [],
        "errors": [message],
    }


def run_plugin_self_test(plugin_path: Path) -> tuple[dict[str, Any], int]:
    module, stdout, stderr, error = _capture_call(lambda: _load_plugin(plugin_path))
    if error is not None:
        return _invalid_self_test(f"evaluator_contract_error: import raised {type(error).__name__}"), 2
    if stdout or stderr:
        return _invalid_self_test("evaluator_contract_error: import emitted stdout or stderr"), 2
    if (
        getattr(module, "EVALUATOR_API_VERSION", None) != PLUGIN_API_VERSION
        or not callable(getattr(module, "evaluate", None))
        or not callable(getattr(module, "self_test", None))
    ):
        return _invalid_self_test("evaluator_contract_error: API version, evaluate(), or self_test() is missing"), 2
    report, stdout, stderr, error = _capture_call(module.self_test)
    if error is not None:
        return _invalid_self_test(f"evaluator_contract_error: self_test raised {type(error).__name__}"), 2
    if stdout or stderr:
        return _invalid_self_test("evaluator_contract_error: self_test emitted stdout or stderr"), 2
    errors = validate_self_test_report(report)
    if errors:
        return _invalid_self_test("; ".join(errors)), 2
    if report.get("valid") is not True:
        return _invalid_self_test("evaluator_contract_error: self_test reported valid=false"), 2
    return report, 0


def _post_call_file_error(path: Path, before: bytes, label: str) -> str | None:
    try:
        if not path.exists():
            return f"Evaluator removed {label}"
        if not path.is_file():
            return f"Evaluator changed {label} into a non-file"
        if path.is_symlink():
            return f"Evaluator replaced {label} with a symbolic link"
        if path.read_bytes() != before:
            return f"Evaluator modified {label}"
    except OSError:
        return f"Evaluator made {label} inaccessible"
    return None


def run_plugin_evaluation(
    plugin_path: Path,
    gold_path: Path,
    predictions_path: Path,
    skill_version: str,
    workflow_counts: dict[str, int],
) -> tuple[dict[str, Any], int]:
    workflow_counts = workflow_counts_from_validator(workflow_counts)
    if any(path.is_symlink() or not path.is_file() for path in (plugin_path, gold_path, predictions_path)):
        return _failure_report(
            "Plugin, Gold, and Predictions must be regular files",
            skill_version=skill_version,
            workflow_counts=workflow_counts,
            code="evaluator_invocation_error",
        ), 2
    if len({plugin_path.resolve(), gold_path.resolve(), predictions_path.resolve()}) != 3:
        return _failure_report(
            "Plugin, Gold, and Predictions paths must be distinct",
            skill_version=skill_version,
            workflow_counts=workflow_counts,
            code="evaluator_invocation_error",
        ), 2
    try:
        before_gold = gold_path.read_bytes()
        before_predictions = predictions_path.read_bytes()
    except OSError:
        return _failure_report(
            "Gold or Predictions could not be read",
            skill_version=skill_version,
            workflow_counts=workflow_counts,
            code="evaluator_invocation_error",
        ), 2
    self_test, self_test_code = run_plugin_self_test(plugin_path)
    metric_name = self_test.get("primary_metric", {}).get("name", "unavailable")
    if self_test_code != 0:
        return _failure_report(
            "; ".join(self_test.get("errors", ["Evaluator self-test failed"])),
            skill_version=skill_version,
            workflow_counts=workflow_counts,
            metric_name=metric_name,
        ), 2
    module, stdout, stderr, error = _capture_call(lambda: _load_plugin(plugin_path))
    if error is not None or stdout or stderr:
        return _failure_report(
            "Evaluator Plugin import failed or emitted output",
            skill_version=skill_version,
            workflow_counts=workflow_counts,
            metric_name=metric_name,
        ), 2
    result, stdout, stderr, error = _capture_call(lambda: module.evaluate(gold_path, predictions_path))
    for path, before, label in (
        (gold_path, before_gold, "Gold"),
        (predictions_path, before_predictions, "Predictions"),
    ):
        post_error = _post_call_file_error(path, before, label)
        if post_error:
            return _failure_report(
                post_error,
                skill_version=skill_version,
                workflow_counts=workflow_counts,
                metric_name=metric_name,
            ), 2
    if error is not None or stdout or stderr:
        return _failure_report(
            "Evaluator evaluate() failed or emitted output",
            skill_version=skill_version,
            workflow_counts=workflow_counts,
            metric_name=metric_name,
        ), 2
    errors = validate_plugin_result(result)
    if errors:
        return _failure_report(
            "; ".join(errors),
            skill_version=skill_version,
            workflow_counts=workflow_counts,
            metric_name=metric_name,
        ), 2
    if result["primary_metric"]["name"] != metric_name:
        return _failure_report(
            "Runtime primary metric differs from registered self-test metric",
            skill_version=skill_version,
            workflow_counts=workflow_counts,
            metric_name=metric_name,
        ), 2
    for field in ("expected_records", "predicted_records", "valid_records"):
        if result[field] != workflow_counts[field]:
            return _failure_report(
                f"Evaluator {field} does not match the frozen Validator result",
                skill_version=skill_version,
                workflow_counts=workflow_counts,
                metric_name=metric_name,
            ), 2
    if result["issues"]:
        report = _failure_report(
            "Evaluator reported an infrastructure issue",
            skill_version=skill_version,
            workflow_counts=workflow_counts,
            metric_name=metric_name,
            code=result["issues"][0]["code"],
        )
        report["issues"] = result["issues"]
        return _canonical(report), 2
    report = {
        "schema_version": REPORT_SCHEMA,
        "partition": "validation",
        "skill_version": skill_version,
        "valid_run": True,
        "expected_records": result["expected_records"],
        "predicted_records": result["predicted_records"],
        "valid_records": result["valid_records"],
        "validator_passed": True,
        "scored_after_validator": True,
        "predictions_frozen": True,
        "primary_metric": result["primary_metric"],
        "metrics": result["metrics"],
        "counts": result["counts"],
        "per_label_metrics": result["per_label_metrics"],
        "task_metrics": result["task_metrics"],
        "error_counts": result["error_counts"],
        "semantic_errors": result["differences"],
        "issues": [],
    }
    return _canonical(report), 0


def project_public_output(unified_validation_path: Path, projected_gold_path: Path) -> dict[str, Any]:
    """Project Unified Validation rows into an evaluator-safe Gold view.

    Frozen Dataset Evaluator plugins read Gold as Unified Prepared v1 records
    but only consume ``sample_id`` and ``public_output``.  This bridge keeps the
    exact six-field envelope while replacing ``input``, ``gold``,
    ``analysis_units``, and ``source`` with redacted placeholders so the true
    Validation Gold is never exposed. Row order and nested insertion order are
    preserved.
    """
    source = Path(unified_validation_path)
    if source.is_symlink() or not source.is_file(): raise ValueError("Unified Validation must be a regular file")
    rows: list[Any] = []
    for line_number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), start=1):
        if not line: raise ValueError(f"Unified Validation line {line_number} is blank")
        row = json.loads(line)
        if not isinstance(row, dict) or set(row) != {"sample_id", "input", "gold", "public_output", "analysis_units", "source"}:
            raise ValueError(f"Unified Validation line {line_number} is not a six-field record")
        rows.append({
            "sample_id": row["sample_id"],
            "input": None,
            "gold": None,
            "public_output": row["public_output"],
            "analysis_units": [],
            "source": {},
        })
    target = Path(projected_gold_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n" for row in rows), encoding="utf-8", newline="\n")
    return {"record_count": len(rows), "gold_source": "redacted_unified_view", "full_validation_gold_read": False}


def workflow_counts_from_validator(counts: Any) -> dict[str, int]:
    """Translate fixed Validator report counts into Evaluator workflow facts."""
    if not isinstance(counts, dict):
        raise ValueError("Evaluator workflow counts must be a mapping")
    predicted = counts.get("predicted_records", counts.get("parsed_records"))
    resolved = {
        "expected_records": counts.get("expected_records"),
        "predicted_records": predicted,
        "valid_records": counts.get("valid_records"),
    }
    if any(not isinstance(value, int) or isinstance(value, bool) for value in resolved.values()):
        raise ValueError("Evaluator workflow counts must provide integer expected/predicted/valid record facts")
    return resolved


def run_plugin_evaluation_from_unified(
    plugin_path: Path,
    unified_validation_path: Path,
    predictions_path: Path,
    skill_version: str,
    workflow_counts: dict[str, int],
) -> tuple[dict[str, Any], int]:
    """Evaluate a Unified Validation through a temporary public-output view."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="creator-evaluator-public-output-") as directory:
        projected = Path(directory) / "public_output.jsonl"
        project_public_output(unified_validation_path, projected)
        return run_plugin_evaluation(plugin_path, projected, predictions_path, skill_version, workflow_counts)


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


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
    parser = argparse.ArgumentParser(description="Run the fixed dataset Evaluator Harness")
    parser.add_argument("--plugin", type=Path, required=True)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--gold", type=Path)
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--skill-version")
    parser.add_argument("--expected-records", type=int)
    parser.add_argument("--predicted-records", type=int)
    parser.add_argument("--valid-records", type=int)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    _force_utf8_streams()
    if args.self_test:
        runtime_values = (
            args.gold, args.predictions, args.skill_version, args.expected_records,
            args.predicted_records, args.valid_records, args.report,
        )
        if any(value is not None for value in runtime_values):
            print(json.dumps(_invalid_self_test("evaluator_contract_error: invalid self-test arguments"), ensure_ascii=False, separators=(",", ":")))
            return 2
        report, code = run_plugin_self_test(args.plugin.resolve())
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
        return code
    required = (
        args.gold, args.predictions, args.skill_version, args.expected_records,
        args.predicted_records, args.valid_records, args.report,
    )
    if any(value is None for value in required):
        return 2
    counts = {
        "expected_records": args.expected_records,
        "predicted_records": args.predicted_records,
        "valid_records": args.valid_records,
    }
    if any(not _is_int(value) or value < 0 for value in counts.values()):
        return 2
    try:
        if args.plugin.is_symlink():
            print("evaluator_harness_error: plugin_symlink", file=sys.stderr)
            return 2
        if not args.plugin.is_file():
            print("evaluator_harness_error: plugin_not_regular_file", file=sys.stderr)
            return 2
        if args.gold.is_symlink() or args.predictions.is_symlink():
            print("evaluator_harness_error: gold_or_predictions_symlink", file=sys.stderr)
            return 2
        if not args.gold.is_file() or not args.predictions.is_file():
            print("evaluator_harness_error: gold_or_predictions_not_regular_file", file=sys.stderr)
            return 2
        report_path = args.report.resolve()
        plugin_path = args.plugin.resolve()
        gold_path = args.gold.resolve()
        predictions_path = args.predictions.resolve()
    except OSError:
        print("evaluator_harness_error: invalid_path", file=sys.stderr)
        return 2
    if report_path in {plugin_path, gold_path, predictions_path}:
        print("evaluator_harness_error: report_path_conflict", file=sys.stderr)
        return 2
    report, code = run_plugin_evaluation(
        plugin_path, args.gold, args.predictions, args.skill_version, counts,
    )
    try:
        _write_json(args.report, report)
    except Exception:
        print("evaluator_harness_error: report_write_failed", file=sys.stderr)
        return 2
    return code


if __name__ == "__main__":
    raise SystemExit(main())
