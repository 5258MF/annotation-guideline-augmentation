"""Validate Error Analyst identity facts and create a Gold-isolated handoff."""
from __future__ import annotations

from typing import Any

SCHEMA = "creator-semantic-error-report-v1"
TOP_FIELDS = {"schema_version", "errors", "patterns", "training_investigation_requests"}
ERROR_FIELDS = {"error_id", "sample_id", "category", "gold_units", "prediction_units", "diagnosis", "pattern_id"}
PATTERN_FIELDS = {"pattern_id", "description", "source_error_ids"}
REQUEST_FIELDS = {"request_id", "pattern_id", "query"}


def validate_error_report(report: Any, semantic_errors: Any) -> list[str]:
    if not isinstance(report, dict) or set(report) != TOP_FIELDS: return ["Error Report has an invalid exact top-level field set"]
    errors: list[str] = []
    if report.get("schema_version") != SCHEMA: errors.append(f"Error Report schema_version must be {SCHEMA}")
    submitted = report.get("errors"); expected = semantic_errors
    if not isinstance(submitted, list) or not isinstance(expected, list): return errors + ["Error Report errors and Evaluation semantic_errors must be arrays"]
    if len(submitted) != len(expected): errors.append("Error Report must preserve every Evaluator semantic error exactly once")
    for index, expected_item in enumerate(expected):
        if index >= len(submitted): break
        item = submitted[index]
        if not isinstance(item, dict) or set(item) != ERROR_FIELDS: errors.append(f"errors[{index}] has an invalid exact field set"); continue
        for field in ("error_id", "sample_id", "category", "gold_units", "prediction_units"):
            source_field = "difference_id" if field == "error_id" else field
            if item.get(field) != expected_item.get(source_field): errors.append(f"errors[{index}].{field} differs from Evaluator authority")
        if not isinstance(item.get("diagnosis"), str) or not item["diagnosis"].strip(): errors.append(f"errors[{index}].diagnosis must be non-empty")
        if not isinstance(item.get("pattern_id"), str) or not item["pattern_id"].strip(): errors.append(f"errors[{index}].pattern_id must be non-empty")
    patterns = report.get("patterns")
    if not isinstance(patterns, list): errors.append("patterns must be an array")
    else:
        seen_patterns: set[str] = set()
        for index, item in enumerate(patterns):
            if not isinstance(item, dict) or set(item) != PATTERN_FIELDS: errors.append(f"patterns[{index}] has an invalid exact field set"); continue
            pattern_id = item.get("pattern_id")
            if not isinstance(pattern_id, str) or not pattern_id.strip(): errors.append(f"patterns[{index}].pattern_id must be non-empty")
            elif pattern_id in seen_patterns: errors.append(f"patterns[{index}].pattern_id must be globally unique")
            else: seen_patterns.add(pattern_id)
    requests = report.get("training_investigation_requests")
    if not isinstance(requests, list): errors.append("training_investigation_requests must be an array")
    else:
        seen_requests: set[str] = set()
        for index, item in enumerate(requests):
            if not isinstance(item, dict) or set(item) != REQUEST_FIELDS: errors.append(f"training_investigation_requests[{index}] has an invalid exact field set"); continue
            request_id = item.get("request_id")
            if not isinstance(request_id, str) or not request_id.strip(): errors.append(f"training_investigation_requests[{index}].request_id must be non-empty")
            elif request_id in seen_requests: errors.append(f"training_investigation_requests[{index}].request_id must be globally unique")
            else: seen_requests.add(request_id)
            target = item.get("pattern_id")
            if not isinstance(target, str) or target not in seen_patterns and not any(isinstance(p, dict) and p.get("pattern_id") == target for p in patterns if isinstance(patterns, list)):
                if not isinstance(target, str) or not target.strip(): errors.append(f"training_investigation_requests[{index}].pattern_id must be non-empty")
                else: errors.append(f"training_investigation_requests[{index}].pattern_id must reference an existing pattern")
    return errors


def has_reliable_revision_trigger(report: Any) -> bool:
    """A reliable revision trigger exists iff at least one legal
    investigation request references an existing pattern.  Only meaningful on
    reports that already passed validate_error_report()."""
    if not isinstance(report, dict): return False
    patterns = {item.get("pattern_id") for item in report.get("patterns", []) if isinstance(item, dict)}
    requests = report.get("training_investigation_requests")
    return isinstance(requests, list) and any(isinstance(item, dict) and item.get("pattern_id") in patterns for item in requests)


def project_revision_handoff(report: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(report, dict) or set(report) != TOP_FIELDS: raise ValueError("Error Report schema is invalid")
    diagnoses = [{"pattern_id": item["pattern_id"], "diagnosis": item["diagnosis"], "source_error_id": item["error_id"]} for item in report["errors"]]
    patterns = [{"pattern_id": item["pattern_id"], "description": item["description"], "source_error_ids": list(item["source_error_ids"])} for item in report["patterns"]]
    requests = [{"request_id": item["request_id"], "pattern_id": item["pattern_id"], "query": item["query"]} for item in report["training_investigation_requests"]]
    return {"schema_version": "creator-revision-induction-handoff-v1", "patterns": patterns, "diagnoses": diagnoses, "pattern_ids": sorted({item["pattern_id"] for item in report["errors"]}), "training_investigation_requests": requests, "source_error_ids": [item["error_id"] for item in report["errors"]]}
