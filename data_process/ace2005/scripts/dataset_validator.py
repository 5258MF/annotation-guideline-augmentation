"""Trusted ACE 2005 Chinese Dataset Validator Plugin.

The Plugin validates only the mechanical prediction contract for the frozen
ACE prepared view.  It does not read reference annotations, make semantic
judgements, or compute evaluation metrics.
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable


VALIDATOR_API_VERSION = "creator-dataset-validator-v1"
ALLOWED_LABELS = {"PER", "ORG", "GPE", "LOC", "FAC", "VEH", "WEA"}
_EXACT_TAG = re.compile(r"<(/?)([A-Z]+)>")


class AnnotationSyntaxError(ValueError):
    """One deterministic inline-annotation syntax failure."""

    def __init__(self, code: str, message: str, position: int) -> None:
        super().__init__(message)
        self.code = code
        self.position = position


def _issue(
    record_index: int | None,
    path: str,
    code: str,
    severity: str,
    message: str,
) -> dict[str, Any]:
    return {
        "record_index": record_index,
        "path": path,
        "code": code,
        "severity": severity,
        "message": message,
    }


def _sort_issues(issues: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        issues,
        key=lambda item: (
            item.get("record_index") is not None,
            -1 if item.get("record_index") is None else item.get("record_index"),
            item.get("path", ""),
            item.get("code", ""),
            item.get("severity", ""),
            item.get("message", ""),
        ),
    )


def _input_issue(
    record_index: int | None,
    path: str,
    code: str,
    message: str,
) -> dict[str, Any]:
    return _issue(record_index, path, code, "fatal", message)


def _prediction_issue(
    record_index: int | None,
    path: str,
    code: str,
    message: str,
) -> dict[str, Any]:
    return _issue(record_index, path, code, "repairable", message)


def _read_non_empty_slots(path: Path) -> tuple[list[Any], list[dict[str, Any]]]:
    """Decode JSONL without shifting later records after malformed slots."""

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read UTF-8 JSONL: {exc}") from exc

    slots: list[Any] = []
    parse_errors: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        slot = len(slots)
        try:
            slots.append(json.loads(line))
        except json.JSONDecodeError as exc:
            slots.append(None)
            parse_errors.append({"slot": slot, "line": line_number, "message": exc.msg})
    return slots, parse_errors


def _validate_input_slots(
    slots: list[Any],
    parse_errors: list[dict[str, Any]],
) -> tuple[list[dict[str, str] | None], list[dict[str, Any]]]:
    records: list[dict[str, str] | None] = []
    issues: list[dict[str, Any]] = []
    parse_by_slot = {item["slot"]: item for item in parse_errors}
    seen_ids: dict[str, int] = {}

    if not slots:
        issues.append(_input_issue(None, "$", "empty_input", "input contains no logical records"))

    for index, value in enumerate(slots):
        local: list[dict[str, Any]] = []
        malformed = parse_by_slot.get(index)
        if malformed is not None:
            local.append(
                _input_issue(
                    index,
                    "$",
                    "invalid_json",
                    f"input slot {index} is invalid JSON: {malformed['message']}",
                )
            )
            records.append(None)
            issues.extend(local)
            continue
        if not isinstance(value, dict):
            local.append(_input_issue(index, "$", "record_not_object", "input record must be a JSON object"))
            records.append(None)
            issues.extend(local)
            continue

        missing = sorted({"sample_id", "text"} - set(value))
        extra = sorted(set(value) - {"sample_id", "text"})
        for field in missing:
            local.append(_input_issue(index, f"$.{field}", "missing_field", f"input field {field!r} is missing"))
        for field in extra:
            local.append(_input_issue(index, f"$.{field}", "extra_field", f"input field {field!r} is not allowed"))

        sample_id = value.get("sample_id")
        text = value.get("text")
        if "sample_id" in value:
            if not isinstance(sample_id, str):
                local.append(_input_issue(index, "$.sample_id", "wrong_type", "input sample_id must be a string"))
            elif not sample_id:
                local.append(_input_issue(index, "$.sample_id", "empty_value", "input sample_id must be non-empty"))
            elif sample_id in seen_ids:
                local.append(
                    _input_issue(
                        index,
                        "$.sample_id",
                        "duplicate_sample_id",
                        f"input sample_id duplicates slot {seen_ids[sample_id]}",
                    )
                )
            else:
                seen_ids[sample_id] = index
        if "text" in value:
            if not isinstance(text, str):
                local.append(_input_issue(index, "$.text", "wrong_type", "input text must be a string"))
            elif not text:
                local.append(_input_issue(index, "$.text", "empty_value", "input text must be non-empty"))
            elif "<" in text or ">" in text:
                local.append(
                    _input_issue(
                        index,
                        "$.text",
                        "inline_syntax_conflict",
                        "ACE prepared input text must not contain literal angle brackets",
                    )
                )

        if local:
            records.append(None)
        else:
            records.append({"sample_id": sample_id, "text": text})
        issues.extend(local)
    return records, issues


def parse_annotation(annotation: str) -> tuple[str, list[dict[str, Any]]]:
    """Parse exact flat ACE inline tags using Python Unicode offsets."""

    plain: list[str] = []
    spans: list[dict[str, Any]] = []
    active: tuple[str, int] | None = None
    cursor = 0
    while cursor < len(annotation):
        character = annotation[cursor]
        if character != "<":
            if character == ">":
                raise AnnotationSyntaxError(
                    "malformed_annotation",
                    "literal '>' is not valid inline annotation text",
                    cursor,
                )
            plain.append(character)
            cursor += 1
            continue

        closing_bracket = annotation.find(">", cursor + 1)
        if closing_bracket < 0:
            raise AnnotationSyntaxError(
                "malformed_annotation",
                "inline tag is missing a closing '>'",
                cursor,
            )
        token = annotation[cursor : closing_bracket + 1]
        match = _EXACT_TAG.fullmatch(token)
        if match is None:
            raise AnnotationSyntaxError(
                "malformed_annotation",
                "inline tags must use the exact form <LABEL> or </LABEL>",
                cursor,
            )
        is_closing = bool(match.group(1))
        label = match.group(2)
        if label not in ALLOWED_LABELS:
            raise AnnotationSyntaxError("unknown_label", f"inline label {label!r} is not allowed", cursor)

        if not is_closing:
            if active is not None:
                raise AnnotationSyntaxError("nested_entity", "inline entities must not be nested", cursor)
            active = (label, len(plain))
        else:
            if active is None or active[0] != label:
                raise AnnotationSyntaxError(
                    "mismatched_closing_tag",
                    f"closing tag </{label}> does not match the active entity",
                    cursor,
                )
            if active[1] == len(plain):
                raise AnnotationSyntaxError("empty_entity", "inline entity content must be non-empty", cursor)
            start = active[1]
            end = len(plain)
            spans.append(
                {
                    "label": label,
                    "start": start,
                    "end": end,
                    "text": "".join(plain[start:end]),
                }
            )
            active = None
        cursor = closing_bracket + 1

    if active is not None:
        raise AnnotationSyntaxError("unclosed_entity", f"inline entity <{active[0]}> is not closed", len(annotation))
    return "".join(plain), spans


def _validate_prediction_slot(
    index: int,
    value: Any,
    source: dict[str, str] | None,
    malformed: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    if malformed is not None:
        return [
            _prediction_issue(
                index,
                "$",
                "invalid_json",
                f"prediction slot {index} is invalid JSON: {malformed['message']}",
            )
        ]
    if not isinstance(value, dict):
        return [_prediction_issue(index, "$", "record_not_object", "prediction record must be a JSON object")]

    missing = sorted({"sample_id", "text", "annotation"} - set(value))
    extra = sorted(set(value) - {"sample_id", "text", "annotation"})
    for field in missing:
        issues.append(_prediction_issue(index, f"$.{field}", "missing_field", f"required field {field!r} is missing"))
    for field in extra:
        issues.append(_prediction_issue(index, f"$.{field}", "extra_field", f"field {field!r} is not allowed"))

    sample_id = value.get("sample_id")
    text = value.get("text")
    annotation = value.get("annotation")
    for field, field_value in (("sample_id", sample_id), ("text", text), ("annotation", annotation)):
        if field not in value:
            continue
        if not isinstance(field_value, str):
            issues.append(_prediction_issue(index, f"$.{field}", "wrong_type", f"prediction {field} must be a string"))
        elif field in {"sample_id", "text"} and not field_value:
            issues.append(_prediction_issue(index, f"$.{field}", "empty_value", f"prediction {field} must be non-empty"))

    if source is not None:
        if isinstance(sample_id, str) and sample_id != source["sample_id"]:
            issues.append(
                _prediction_issue(
                    index,
                    "$.sample_id",
                    "immutable_field_changed",
                    "prediction sample_id must equal input sample_id exactly",
                )
            )
        if isinstance(text, str) and text != source["text"]:
            issues.append(
                _prediction_issue(
                    index,
                    "$.text",
                    "immutable_field_changed",
                    "prediction text must equal input text exactly",
                )
            )

    shape_valid = (
        not missing
        and not extra
        and isinstance(sample_id, str)
        and bool(sample_id)
        and isinstance(text, str)
        and bool(text)
        and isinstance(annotation, str)
        and source is not None
        and sample_id == source["sample_id"]
        and text == source["text"]
    )
    if shape_valid:
        try:
            plain_text, _ = parse_annotation(annotation)
        except AnnotationSyntaxError as exc:
            issues.append(
                _prediction_issue(
                    index,
                    "$.annotation",
                    exc.code,
                    f"{exc} at Unicode offset {exc.position}",
                )
            )
        else:
            if plain_text != source["text"]:
                issues.append(
                    _prediction_issue(
                        index,
                        "$.annotation",
                        "annotation_text_mismatch",
                        "removing valid inline tags must reproduce input text exactly",
                    )
                )
    return _sort_issues(issues)


def validate(input_path: Path, predictions_path: Path) -> dict[str, Any]:
    """Validate ACE predictions without accessing reference annotations."""

    try:
        input_slots, input_parse_errors = _read_non_empty_slots(input_path)
    except ValueError as exc:
        return {
            "counts": {"expected_records": 0, "parsed_records": 0, "valid_records": 0},
            "issues": [_input_issue(None, "$", "invalid_input", str(exc))],
        }
    try:
        prediction_slots, prediction_parse_errors = _read_non_empty_slots(predictions_path)
    except ValueError as exc:
        return {
            "counts": {"expected_records": len(input_slots), "parsed_records": 0, "valid_records": 0},
            "issues": [_prediction_issue(None, "$", "invalid_json", str(exc))],
        }

    input_records, issues = _validate_input_slots(input_slots, input_parse_errors)
    expected_records = len(input_slots)
    parsed_records = len(prediction_slots) - len(prediction_parse_errors)
    if len(prediction_slots) != expected_records:
        issues.append(
            _prediction_issue(
                None,
                "$",
                "record_count_mismatch",
                f"expected {expected_records} prediction slots but received {len(prediction_slots)}",
            )
        )

    malformed_by_slot = {item["slot"]: item for item in prediction_parse_errors}
    valid_records = 0
    for index, source in enumerate(input_records):
        if index >= len(prediction_slots):
            continue
        record_issues = _validate_prediction_slot(
            index,
            prediction_slots[index],
            source,
            malformed_by_slot.get(index),
        )
        issues.extend(record_issues)
        if source is not None and not record_issues:
            valid_records += 1

    for index in range(expected_records, len(prediction_slots)):
        issues.extend(
            _validate_prediction_slot(
                index,
                prediction_slots[index],
                None,
                malformed_by_slot.get(index),
            )
        )

    return {
        "counts": {
            "expected_records": expected_records,
            "parsed_records": parsed_records,
            "valid_records": valid_records,
        },
        "issues": _sort_issues(issues),
    }


def _write_jsonl(path: Path, records: list[Any]) -> None:
    path.write_text(
        "".join(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n" for record in records),
        encoding="utf-8",
    )


def _outcome(report: dict[str, Any]) -> str:
    if any(item.get("severity") == "fatal" for item in report.get("issues", [])):
        return "fatal"
    return "repairable" if report.get("issues") else "valid"


def self_test() -> dict[str, Any]:
    """Execute deterministic synthetic files through this Plugin's validate API."""

    cases: list[dict[str, Any]] = [
        {
            "case_id": "fatal-input-json",
            "coverage": ["malformed"],
            "expected_outcome": "fatal",
            "expected_issue_codes": ["invalid_json"],
            "input": "{\n",
            "predictions": [{"sample_id": "x", "text": "甲", "annotation": "甲"}],
        },
        {
            "case_id": "repairable-count",
            "coverage": ["malformed"],
            "expected_outcome": "repairable",
            "expected_issue_codes": ["record_count_mismatch"],
            "input": [{"sample_id": "x", "text": "甲"}, {"sample_id": "y", "text": "乙"}],
            "predictions": [{"sample_id": "x", "text": "甲", "annotation": "甲"}],
        },
        {
            "case_id": "repairable-nested",
            "coverage": ["malformed", "task_specific"],
            "expected_outcome": "repairable",
            "expected_issue_codes": ["nested_entity"],
            "input": [{"sample_id": "x", "text": "甲"}],
            "predictions": [{"sample_id": "x", "text": "甲", "annotation": "<PER><ORG>甲</ORG></PER>"}],
        },
        {
            "case_id": "repairable-prediction-json",
            "coverage": ["malformed"],
            "expected_outcome": "repairable",
            "expected_issue_codes": ["invalid_json"],
            "input": [{"sample_id": "x", "text": "甲"}, {"sample_id": "y", "text": "乙"}],
            "predictions": "{\n{\"sample_id\":\"y\",\"text\":\"乙\",\"annotation\":\"乙\"}\n",
        },
        {
            "case_id": "repairable-unknown-label",
            "coverage": ["malformed", "task_specific"],
            "expected_outcome": "repairable",
            "expected_issue_codes": ["unknown_label"],
            "input": [{"sample_id": "x", "text": "中国"}],
            "predictions": [{"sample_id": "x", "text": "中国", "annotation": "<COUNTRY>中国</COUNTRY>"}],
        },
        {
            "case_id": "valid-adjacent-and-ampersand",
            "coverage": ["task_specific", "valid"],
            "expected_outcome": "valid",
            "expected_issue_codes": [],
            "input": [{"sample_id": "x", "text": "甲&乙"}],
            "predictions": [{"sample_id": "x", "text": "甲&乙", "annotation": "<PER>甲</PER>&<ORG>乙</ORG>"}],
        },
        {
            "case_id": "valid-mechanically-legal-label",
            "coverage": ["task_specific", "valid"],
            "expected_outcome": "valid",
            "expected_issue_codes": [],
            "input": [{"sample_id": "x", "text": "中国代表团"}],
            "predictions": [{"sample_id": "x", "text": "中国代表团", "annotation": "<PER>中国</PER>代表团"}],
        },
        {
            "case_id": "valid-no-entity",
            "coverage": ["valid"],
            "expected_outcome": "valid",
            "expected_issue_codes": [],
            "input": [{"sample_id": "x", "text": "中国代表团"}],
            "predictions": [{"sample_id": "x", "text": "中国代表团", "annotation": "中国代表团"}],
        },
    ]

    results: list[dict[str, Any]] = []
    errors: list[str] = []
    with tempfile.TemporaryDirectory(prefix="ace-validator-self-test-") as directory:
        root = Path(directory)
        for case in cases:
            input_path = root / f"{case['case_id']}-input.jsonl"
            predictions_path = root / f"{case['case_id']}-predictions.jsonl"
            if isinstance(case["input"], str):
                input_path.write_text(case["input"], encoding="utf-8")
            else:
                _write_jsonl(input_path, case["input"])
            if isinstance(case["predictions"], str):
                predictions_path.write_text(case["predictions"], encoding="utf-8")
            else:
                _write_jsonl(predictions_path, case["predictions"])

            report = validate(input_path, predictions_path)
            actual_outcome = _outcome(report)
            actual_codes = sorted({item["code"] for item in report.get("issues", [])})
            expected_codes = sorted(set(case["expected_issue_codes"]))
            passed = actual_outcome == case["expected_outcome"] and actual_codes == expected_codes
            if not passed:
                errors.append(
                    f"{case['case_id']}: expected {case['expected_outcome']} {expected_codes}, "
                    f"got {actual_outcome} {actual_codes}"
                )
            results.append(
                {
                    "case_id": case["case_id"],
                    "coverage": sorted(set(case["coverage"])),
                    "expected_outcome": case["expected_outcome"],
                    "actual_outcome": actual_outcome,
                    "expected_issue_codes": expected_codes,
                    "actual_issue_codes": actual_codes,
                    "passed": passed,
                }
            )

    results.sort(key=lambda item: item["case_id"])
    covered_cases = sorted({coverage for item in results for coverage in item["coverage"]})
    outcomes = {item["actual_outcome"] for item in results}
    if not {"valid", "malformed", "task_specific"}.issubset(covered_cases):
        errors.append("self-test must cover valid, malformed, and task_specific")
    if not {"valid", "repairable", "fatal"}.issubset(outcomes):
        errors.append("self-test must exercise valid, repairable, and fatal outcomes")

    return {
        "schema_version": "creator-validator-self-test-v2",
        "api_version": VALIDATOR_API_VERSION,
        "valid": not errors and all(item["passed"] for item in results),
        "covered_cases": covered_cases,
        "case_results": results,
        "errors": errors,
    }
