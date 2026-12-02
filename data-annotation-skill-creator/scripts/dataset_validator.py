"""Trusted CEC dataset Validator Plugin for Creator.

The module is deliberately self-contained because Creator snapshots this one
file into a Skill.  ``verify_cec.py`` reuses the placement helpers below for
the dataset-local compatibility command, but this Plugin does not depend on
that command or on Creator itself.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Iterable


VALIDATOR_API_VERSION = "creator-dataset-validator-v1"
ALLOWED_LABELS = {"Participant", "Denoter", "Time", "Location", "Object"}
PLACEMENT_CODES = {"E009", "E010", "E012"}


def _is_non_empty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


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


def find_all_occurrences(text: str, substring: str) -> list[int]:
    """Return every left-to-right occurrence start, including overlaps."""

    if not substring:
        return []
    positions: list[int] = []
    start = 0
    while True:
        position = text.find(substring, start)
        if position < 0:
            return positions
        positions.append(position)
        start = position + 1


def placement_issues(
    text: str,
    elements: list[dict[str, str]],
    record_index: int | None = None,
) -> list[dict[str, Any]]:
    """Apply the CEC E009/E010/E012 placement contract.

    E010 counts all labels together and consumes occurrence capacity in element
    order.  E012 is a separate forward, non-overlapping scan.  A missing
    surface receives E009 only, preserving the historical CEC distinction.
    """

    issues: list[dict[str, Any]] = []
    occurrences_by_surface: dict[str, list[int]] = {}
    indices_by_surface: dict[str, list[int]] = {}
    for index, element in enumerate(elements):
        surface = element["text"]
        indices_by_surface.setdefault(surface, []).append(index)
        if surface not in occurrences_by_surface:
            occurrences_by_surface[surface] = find_all_occurrences(text, surface)

    for surface, indices in indices_by_surface.items():
        occurrences = occurrences_by_surface[surface]
        if not occurrences:
            for index in indices:
                issues.append(
                    _issue(
                        record_index,
                        f"$.elements[{index}].text",
                        "E009",
                        "repairable",
                        f"{surface!r} is absent from the source text",
                    )
                )
        elif len(indices) > len(occurrences):
            for index in indices[len(occurrences) :]:
                issues.append(
                    _issue(
                        record_index,
                        f"$.elements[{index}].text",
                        "E010",
                        "repairable",
                        f"{surface!r} is annotated more times than its source occurrences",
                    )
                )

    cursor = 0
    for index, element in enumerate(elements):
        surface = element["text"]
        position = text.find(surface, cursor)
        if position >= 0:
            cursor = position + len(surface)
            continue
        # E009 already explains a completely absent surface.  E012 only
        # applies when the surface exists but cannot be placed after cursor.
        if text.find(surface) >= 0:
            issues.append(
                _issue(
                    record_index,
                    f"$.elements[{index}].text",
                    "E012",
                    "repairable",
                    f"{surface!r} cannot be placed after the current cursor {cursor}",
                )
            )
    return _sort_issues(issues)


def _read_non_empty_slots(path: Path) -> tuple[list[Any], list[dict[str, Any]]]:
    """Read JSONL while preserving non-empty slot positions.

    A malformed line occupies a slot as ``None``; later records therefore
    never shift left during alignment.
    """

    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read UTF-8 JSONL: {exc}") from exc

    slots: list[Any] = []
    errors: list[dict[str, Any]] = []
    for line_number, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        slot = len(slots)
        try:
            slots.append(json.loads(line))
        except json.JSONDecodeError as exc:
            slots.append(None)
            errors.append(
                {
                    "slot": slot,
                    "line": line_number,
                    "message": exc.msg,
                }
            )
    return slots, errors


def _input_fatal(
    index: int | None,
    path: str,
    message: str,
    code: str = "invalid_input",
) -> dict[str, Any]:
    return _issue(index, path, code, "fatal", message)


def _prediction_issue(
    index: int,
    path: str,
    code: str,
    message: str,
) -> dict[str, Any]:
    return _issue(index, path, code, "repairable", message)


def _validate_input_slots(
    slots: list[Any],
    parse_errors: list[dict[str, Any]],
) -> tuple[list[dict[str, Any] | None], list[dict[str, Any]]]:
    records: list[dict[str, Any] | None] = []
    issues: list[dict[str, Any]] = []
    parse_by_slot = {item["slot"]: item for item in parse_errors}
    for index, value in enumerate(slots):
        if index in parse_by_slot:
            detail = parse_by_slot.get(index, {})
            issues.append(
                _input_fatal(
                    index,
                    "$",
                    f"input slot {index} is invalid JSON: {detail.get('message', 'invalid JSON')}",
                    "invalid_json",
                )
            )
            records.append(None)
            continue
        if value is None:
            issues.append(_input_fatal(index, "$", "input record must be a JSON object"))
            records.append(None)
            continue
        if not isinstance(value, dict):
            issues.append(_input_fatal(index, "$", "input record must be a JSON object"))
            records.append(None)
            continue
        missing = sorted({"text"} - set(value))
        extra = sorted(set(value) - {"text"})
        for field in missing:
            issues.append(_input_fatal(index, f"$.{field}", f"input field {field!r} is missing"))
        for field in extra:
            issues.append(_input_fatal(index, f"$.{field}", f"input field {field!r} is not allowed"))
        text = value.get("text")
        if not isinstance(text, str):
            issues.append(_input_fatal(index, "$.text", "input text must be a string"))
        elif not text:
            issues.append(_input_fatal(index, "$.text", "input text must be non-empty", "empty_text"))
        if missing or extra or not isinstance(text, str) or not text:
            records.append(None)
        else:
            records.append({"text": text})
    if not slots:
        issues.append(_input_fatal(None, "$", "input contains no logical records"))
    return records, issues


def _validate_prediction_slot(
    index: int,
    value: Any,
    source: dict[str, Any] | None,
    malformed: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    issues: list[dict[str, Any]] = []
    if malformed is not None:
        issues.append(
            _prediction_issue(
                index,
                "$",
                "invalid_json",
                f"prediction slot {index} is invalid JSON: {malformed.get('message', 'invalid JSON') if malformed else 'invalid JSON'}",
            )
        )
        return None, issues
    if value is None:
        return None, [_prediction_issue(index, "$", "record_not_object", "prediction record must be a JSON object")]
    if not isinstance(value, dict):
        return None, [_prediction_issue(index, "$", "record_not_object", "prediction record must be a JSON object")]

    missing = sorted({"text", "elements"} - set(value))
    extra = sorted(set(value) - {"text", "elements"})
    for field in missing:
        issues.append(_prediction_issue(index, f"$.{field}", "missing_field", f"required field {field!r} is missing"))
    for field in extra:
        issues.append(_prediction_issue(index, f"$.{field}", "extra_field", f"field {field!r} is not allowed"))

    text = value.get("text")
    elements = value.get("elements")
    if not isinstance(text, str):
        issues.append(_prediction_issue(index, "$.text", "wrong_type", "prediction text must be a string"))
    elif not text:
        issues.append(_prediction_issue(index, "$.text", "empty_text", "prediction text must be non-empty"))
    if not isinstance(elements, list):
        issues.append(_prediction_issue(index, "$.elements", "wrong_type", "prediction elements must be an array"))

    valid_elements: list[dict[str, str]] = []
    if isinstance(elements, list):
        for element_index, element in enumerate(elements):
            item_path = f"$.elements[{element_index}]"
            if not isinstance(element, dict):
                issues.append(_prediction_issue(index, item_path, "wrong_type", "element must be an object"))
                continue
            missing_element = sorted({"type", "text"} - set(element))
            extra_element = sorted(set(element) - {"type", "text"})
            for field in missing_element:
                issues.append(_prediction_issue(index, f"{item_path}.{field}", "missing_field", f"element field {field!r} is missing"))
            for field in extra_element:
                issues.append(_prediction_issue(index, f"{item_path}.{field}", "extra_field", f"element field {field!r} is not allowed"))
            label = element.get("type")
            surface = element.get("text")
            if not isinstance(label, str):
                issues.append(_prediction_issue(index, f"{item_path}.type", "wrong_type", "element type must be a string"))
            elif label not in ALLOWED_LABELS:
                issues.append(_prediction_issue(index, f"{item_path}.type", "unknown_label", f"label {label!r} is not allowed"))
            if not isinstance(surface, str):
                issues.append(_prediction_issue(index, f"{item_path}.text", "wrong_type", "element text must be a string"))
            elif not surface:
                issues.append(_prediction_issue(index, f"{item_path}.text", "empty_surface", "element text must be non-empty"))
            if (
                not missing_element
                and not extra_element
                and isinstance(label, str)
                and label in ALLOWED_LABELS
                and isinstance(surface, str)
                and surface
            ):
                valid_elements.append({"type": label, "text": surface})

    if source is not None and isinstance(text, str) and text != source["text"]:
        issues.append(_prediction_issue(index, "$.text", "immutable_field_changed", "prediction text must equal input text exactly"))

    # Placement is meaningful only after the record shape and immutable text
    # have been established.  This prevents a changed text field from causing
    # misleading E009/E012 reports.
    structurally_valid = (
        not missing
        and not extra
        and isinstance(text, str)
        and bool(text)
        and isinstance(elements, list)
        and len(valid_elements) == len(elements)
        and source is not None
        and text == source["text"]
    )
    if structurally_valid:
        issues.extend(placement_issues(source["text"], valid_elements, index))
    if issues:
        return None, _sort_issues(issues)
    return {"text": text, "elements": valid_elements}, []


def validate(input_path: Path, predictions_path: Path) -> dict[str, Any]:
    """Validate CEC predictions without shifting malformed JSONL slots."""

    try:
        input_slots, input_parse_errors = _read_non_empty_slots(input_path)
    except ValueError as exc:
        return {
            "counts": {"expected_records": 0, "parsed_records": 0, "valid_records": 0},
            "issues": [_input_fatal(None, "$", str(exc), "invalid_input")],
        }
    try:
        prediction_slots, prediction_parse_errors = _read_non_empty_slots(predictions_path)
    except ValueError as exc:
        # The input universe is known, but predictions are not parseable as a
        # file.  It remains a repairable prediction-side failure.
        return {
            "counts": {"expected_records": len(input_slots), "parsed_records": 0, "valid_records": 0},
            "issues": _sort_issues([
                _prediction_issue(None, "$", "invalid_json", str(exc)),
            ]),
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
        _, record_issues = _validate_prediction_slot(
            index,
            prediction_slots[index],
            source,
            malformed_by_slot.get(index),
        )
        issues.extend(record_issues)
        if source is not None and not record_issues:
            valid_records += 1

    # Validate extra prediction slots for their own structural errors, while
    # never trying to align them to an input record that does not exist.
    for index in range(expected_records, len(prediction_slots)):
        _, record_issues = _validate_prediction_slot(
            index,
            prediction_slots[index],
            None,
            malformed_by_slot.get(index),
        )
        issues.extend(record_issues)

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
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )


def _outcome(report: dict[str, Any]) -> str:
    issues = report.get("issues", [])
    if any(item.get("severity") == "fatal" for item in issues):
        return "fatal"
    return "repairable" if issues else "valid"


def self_test() -> dict[str, Any]:
    """Run deterministic synthetic cases through this Plugin's own API."""

    cases = [
        {
            "case_id": "fatal-input-json",
            "coverage": ["malformed"],
            "expected_outcome": "fatal",
            "expected_issue_codes": ["invalid_json"],
            "input": "{\n",
            "predictions": [{"text": "ok", "elements": []}],
        },
        {
            "case_id": "repairable-count",
            "coverage": ["malformed"],
            "expected_outcome": "repairable",
            "expected_issue_codes": ["record_count_mismatch"],
            "input": [{"text": "甲"}, {"text": "乙"}],
            "predictions": [{"text": "甲", "elements": []}],
        },
        {
            "case_id": "repairable-e009",
            "coverage": ["task_specific"],
            "expected_outcome": "repairable",
            "expected_issue_codes": ["E009"],
            "input": [{"text": "甲"}],
            "predictions": [{"text": "甲", "elements": [{"type": "Object", "text": "乙"}]}],
        },
        {
            "case_id": "repairable-e010",
            "coverage": ["task_specific"],
            "expected_outcome": "repairable",
            "expected_issue_codes": ["E010", "E012"],
            "input": [{"text": "甲乙甲"}],
            "predictions": [{
                "text": "甲乙甲",
                "elements": [
                    {"type": "Object", "text": "甲"},
                    {"type": "Object", "text": "甲"},
                    {"type": "Object", "text": "甲"},
                ],
            }],
        },
        {
            "case_id": "repairable-e012",
            "coverage": ["task_specific"],
            "expected_outcome": "repairable",
            "expected_issue_codes": ["E012"],
            "input": [{"text": "aaa"}],
            "predictions": [{
                "text": "aaa",
                "elements": [
                    {"type": "Object", "text": "aa"},
                    {"type": "Object", "text": "aa"},
                ],
            }],
        },
        {
            "case_id": "repairable-invalid-label",
            "coverage": ["malformed", "task_specific"],
            "expected_outcome": "repairable",
            "expected_issue_codes": ["unknown_label"],
            "input": [{"text": "甲"}],
            "predictions": [{"text": "甲", "elements": [{"type": "Unknown", "text": "甲"}]}],
        },
        {
            "case_id": "repairable-prediction-json",
            "coverage": ["malformed"],
            "expected_outcome": "repairable",
            "expected_issue_codes": ["invalid_json"],
            "input": [{"text": "甲"}, {"text": "乙"}],
            "predictions": "{\n{\"text\": \"乙\", \"elements\": []}\n",
        },
        {
            "case_id": "valid-basic",
            "coverage": ["valid"],
            "expected_outcome": "valid",
            "expected_issue_codes": [],
            "input": [{"text": "甲乙"}],
            "predictions": [{
                "text": "甲乙",
                "elements": [{"type": "Object", "text": "甲"}],
            }],
        },
    ]

    results: list[dict[str, Any]] = []
    errors: list[str] = []
    with tempfile.TemporaryDirectory(prefix="cec-validator-self-test-") as directory:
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
                    f"{case['case_id']}: expected outcome {case['expected_outcome']} with codes {expected_codes}, "
                    f"got outcome {actual_outcome} with codes {actual_codes}"
                )
            results.append({
                "case_id": case["case_id"],
                "coverage": sorted(set(case["coverage"])),
                "expected_outcome": case["expected_outcome"],
                "actual_outcome": actual_outcome,
                "expected_issue_codes": expected_codes,
                "actual_issue_codes": actual_codes,
                "passed": passed,
            })

    results.sort(key=lambda item: item["case_id"])
    covered_cases = sorted({tag for case in results for tag in case["coverage"]})
    observed = {case["actual_outcome"] for case in results}
    if not {"valid", "malformed", "task_specific"}.issubset(covered_cases):
        errors.append("self-test must cover valid, malformed, and task_specific")
    if not {"valid", "repairable", "fatal"}.issubset(observed):
        errors.append("self-test must exercise valid, repairable, and fatal outcomes")

    return {
        "schema_version": "creator-validator-self-test-v2",
        "api_version": VALIDATOR_API_VERSION,
        "valid": not errors and all(item["passed"] for item in results),
        "covered_cases": covered_cases,
        "case_results": results,
        "errors": errors,
    }
