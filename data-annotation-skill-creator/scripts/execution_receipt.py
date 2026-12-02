"""Fixed Validation execution receipt and deterministic repair termination."""
from __future__ import annotations

from typing import Any

try:
    from .validation_progress import normalized_issues
except ImportError:  # pragma: no cover
    from validation_progress import normalized_issues

SCHEMA = "creator-execution-receipt-v1"
FIELDS = {"schema_version", "skill_version", "attempts", "terminal_decision"}
ATTEMPT_FIELDS = {"attempt", "validator_exit_code", "report_path", "normalized_issues"}
SHARDED_SCHEMA = "creator-execution-receipt-v2"
SHARDED_FIELDS = {"schema_version", "skill_version", "shard_size", "shard_count", "total_records", "fanout_manifest_path", "shards", "terminal_decision"}
SHARD_FIELDS = {"shard_id", "start_index", "end_index_exclusive", "record_count", "predictions_path", "validator_report_path", "execution_receipt_path"}


def build_execution_receipt(skill_version: str, reports: list[tuple[str, int, dict[str, Any]]]) -> dict[str, Any]:
    if not reports: raise ValueError("at least one Validator attempt is required")
    attempts: list[dict[str, Any]] = []; seen: set[tuple[tuple[Any, ...], ...]] = set(); terminal = None
    for index, (path, exit_code, report) in enumerate(reports, 1):
        issues = normalized_issues(report)
        attempts.append({"attempt": index, "validator_exit_code": exit_code, "report_path": path, "normalized_issues": [list(item) for item in issues]})
        if exit_code == 0: terminal = "complete"
        elif exit_code == 2: terminal = "fatal"
        elif issues in seen: terminal = "no_progress"
        else: seen.add(issues)
    if terminal is None: terminal = "repair"
    return {"schema_version": SCHEMA, "skill_version": skill_version, "attempts": attempts, "terminal_decision": terminal}


def validate_execution_receipt(value: Any, *, workspace, expected_skill_version: str) -> list[str]:
    try:
        from .annotation_common import load_json, resolve_relative_path
    except ImportError:  # pragma: no cover
        from annotation_common import load_json, resolve_relative_path
    if not isinstance(value, dict) or set(value) != FIELDS: return ["Execution Receipt has an invalid exact field set"]
    errors: list[str] = []
    if value.get("schema_version") != SCHEMA: errors.append(f"Execution Receipt schema_version must be {SCHEMA}")
    if value.get("skill_version") != expected_skill_version: errors.append("Execution Receipt skill_version mismatch")
    attempts = value.get("attempts")
    if not isinstance(attempts, list) or not attempts: return errors + ["Execution Receipt attempts must be non-empty"]
    source: list[tuple[str, int, dict[str, Any]]] = []
    for index, item in enumerate(attempts, 1):
        if not isinstance(item, dict) or set(item) != ATTEMPT_FIELDS: errors.append(f"attempts[{index - 1}] has an invalid exact field set"); continue
        if item.get("attempt") != index: errors.append("Execution Receipt attempts must be consecutively numbered")
        exit_code = item.get("validator_exit_code")
        if exit_code not in {0, 1, 2}: errors.append("Validator exit code must be 0, 1 or 2"); continue
        try:
            path = resolve_relative_path(workspace, item.get("report_path"), must_exist=True)
            if path.is_symlink() or not path.is_file(): raise ValueError("attempt report must be a regular file")
            report = load_json(path); normalized = [list(row) for row in normalized_issues(report)]
            if item.get("normalized_issues") != normalized: errors.append(f"attempts[{index - 1}].normalized_issues mismatch")
            source.append((item["report_path"], exit_code, report))
        except (OSError, UnicodeError, ValueError) as exc: errors.append(f"attempts[{index - 1}].report_path invalid: {exc}")
    if not errors:
        expected = build_execution_receipt(expected_skill_version, source)
        if value != expected: errors.append("Execution Receipt differs from deterministic recomputation")
    return errors


def build_sharded_execution_receipt(
    skill_version: str,
    *,
    shard_size: int,
    total_records: int,
    fanout_manifest_path: str,
    shards: list[dict[str, Any]],
) -> dict[str, Any]:
    if not isinstance(shard_size, int) or isinstance(shard_size, bool) or shard_size < 1:
        raise ValueError("shard_size must be a positive integer")
    if not isinstance(total_records, int) or isinstance(total_records, bool) or total_records < 1:
        raise ValueError("total_records must be a positive integer")
    if not isinstance(fanout_manifest_path, str) or not fanout_manifest_path:
        raise ValueError("fanout_manifest_path must be non-empty")
    expected_start = 0
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(shards, 1):
        if not isinstance(item, dict) or set(item) != SHARD_FIELDS:
            raise ValueError(f"shards[{index - 1}] has an invalid exact field set")
        if item.get("shard_id") != f"shard-{index:04d}":
            raise ValueError("shard IDs must be consecutive and ordered")
        if item.get("start_index") != expected_start:
            raise ValueError("shard coverage must be contiguous from index 0")
        end = item.get("end_index_exclusive"); count = item.get("record_count")
        if not isinstance(end, int) or not isinstance(count, int) or end <= expected_start or count != end - expected_start:
            raise ValueError("shard boundaries/count are invalid")
        for field in ("predictions_path", "validator_report_path", "execution_receipt_path"):
            if not isinstance(item.get(field), str) or not item[field]:
                raise ValueError(f"shard {field} must be non-empty")
        normalized.append(dict(item)); expected_start = end
    if expected_start != total_records:
        raise ValueError("shard coverage does not equal total_records")
    return {
        "schema_version": SHARDED_SCHEMA,
        "skill_version": skill_version,
        "shard_size": shard_size,
        "shard_count": len(normalized),
        "total_records": total_records,
        "fanout_manifest_path": fanout_manifest_path,
        "shards": normalized,
        "terminal_decision": "complete",
    }


def validate_sharded_execution_receipt(value: Any, *, expected_skill_version: str) -> list[str]:
    if not isinstance(value, dict) or set(value) != SHARDED_FIELDS:
        return ["Sharded Execution Receipt has an invalid exact field set"]
    try:
        expected = build_sharded_execution_receipt(
            expected_skill_version,
            shard_size=value.get("shard_size"),
            total_records=value.get("total_records"),
            fanout_manifest_path=value.get("fanout_manifest_path"),
            shards=value.get("shards") if isinstance(value.get("shards"), list) else [],
        )
    except (TypeError, ValueError) as exc:
        return [str(exc)]
    return [] if value == expected else ["Sharded Execution Receipt differs from deterministic recomputation"]
