"""Trusted ACE 2005 Chinese Dataset Evaluator Plugin.

Scores exact head-mention spans recovered from the prepared inline format.
This module is intentionally independent from the ACE Dataset Validator.
"""

from __future__ import annotations

import json
import math
import re
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any


EVALUATOR_API_VERSION = "creator-dataset-evaluator-v1"
RESULT_SCHEMA = "creator-dataset-evaluator-result-v1"
SELF_TEST_SCHEMA = "creator-evaluator-self-test-v2"
LABELS = ("FAC", "GPE", "LOC", "ORG", "PER", "VEH", "WEA")
TAG = re.compile(r"<(/?)([A-Z]+)>")
CATEGORIES = (
    "same_boundary_different_label", "gold_only", "prediction_only",
)


class AnnotationError(ValueError):
    pass


def _issue(record_index: int | None, path: str, code: str, message: str) -> dict[str, Any]:
    return {"record_index": record_index, "path": path, "code": code, "message": message}


def _empty_error_counts() -> dict[str, int]:
    return {
        "same_boundary_different_label": 0,
        "gold_only": 0,
        "prediction_only": 0,
        "records_with_errors": 0,
    }


def _metric(tp: int, fp: int, fn: int) -> dict[str, float]:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def _result_failure(expected: int, predicted: int, valid: int, issues: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": RESULT_SCHEMA,
        "expected_records": expected,
        "predicted_records": predicted,
        "valid_records": valid,
        "primary_metric": {"name": "micro_f1", "value": None, "higher_is_better": True},
        "metrics": {"micro_f1": None},
        "counts": {},
        "per_label_metrics": {},
        "task_metrics": {},
        "error_counts": _empty_error_counts(),
        "differences": [],
        "issues": issues,
    }


def _read_slots(path: Path) -> tuple[list[Any], list[int]]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read UTF-8 JSONL: {exc}") from exc
    rows: list[Any] = []
    malformed: list[int] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            malformed.append(len(rows))
            rows.append(None)
    return rows, malformed


def _parse_annotation(annotation: str, expected_text: str) -> list[dict[str, Any]]:
    plain: list[str] = []
    units: list[dict[str, Any]] = []
    open_label: str | None = None
    open_start = 0
    cursor = 0
    while cursor < len(annotation):
        if annotation[cursor] == "<":
            match = TAG.match(annotation, cursor)
            if match is None:
                raise AnnotationError("invalid inline tag")
            closing, label = match.groups()
            if label not in LABELS:
                raise AnnotationError("unknown inline label")
            if closing:
                if open_label != label:
                    raise AnnotationError("mismatched closing tag")
                end = len(plain)
                if end == open_start:
                    raise AnnotationError("empty inline entity")
                entity_text = "".join(plain[open_start:end])
                units.append({
                    "start": open_start, "end": end, "label": label, "text": entity_text,
                })
                open_label = None
            else:
                if open_label is not None:
                    raise AnnotationError("nested inline entity")
                open_label = label
                open_start = len(plain)
            cursor = match.end()
            continue
        if annotation[cursor] == ">":
            raise AnnotationError("unmatched closing bracket")
        plain.append(annotation[cursor])
        cursor += 1
    if open_label is not None:
        raise AnnotationError("unclosed inline entity")
    if "".join(plain) != expected_text:
        raise AnnotationError("annotation does not reproduce text")
    return units


def _unit_tuple(unit: dict[str, Any]) -> tuple[int, int, str, str]:
    return (unit["start"], unit["end"], unit["label"], unit["text"])


def _compare_record(
    record_index: int,
    sample_id: str,
    gold_units: list[dict[str, Any]],
    prediction_units: list[dict[str, Any]],
) -> tuple[Counter, Counter, list[dict[str, Any]]]:
    gold_counter = Counter(_unit_tuple(unit) for unit in gold_units)
    prediction_counter = Counter(_unit_tuple(unit) for unit in prediction_units)
    exact = gold_counter & prediction_counter
    gold_remaining = gold_counter - exact
    prediction_remaining = prediction_counter - exact
    gold_by_boundary: dict[tuple[int, int], list[tuple[int, int, str, str]]] = {}
    prediction_by_boundary: dict[tuple[int, int], list[tuple[int, int, str, str]]] = {}
    for unit, count in gold_remaining.items():
        gold_by_boundary.setdefault(unit[:2], []).extend([unit] * count)
    for unit, count in prediction_remaining.items():
        prediction_by_boundary.setdefault(unit[:2], []).extend([unit] * count)
    raw: list[tuple[str, list[tuple[int, int, str, str]], list[tuple[int, int, str, str]]]] = []
    for boundary in sorted(set(gold_by_boundary) | set(prediction_by_boundary)):
        gold_group = sorted(gold_by_boundary.get(boundary, []), key=lambda unit: unit[2])
        prediction_group = sorted(prediction_by_boundary.get(boundary, []), key=lambda unit: unit[2])
        pair_count = min(len(gold_group), len(prediction_group))
        for index in range(pair_count):
            raw.append(("same_boundary_different_label", [gold_group[index]], [prediction_group[index]]))
        for unit in gold_group[pair_count:]:
            raw.append(("gold_only", [unit], []))
        for unit in prediction_group[pair_count:]:
            raw.append(("prediction_only", [], [unit]))
    def convert(unit: tuple[int, int, str, str]) -> dict[str, Any]:
        return {"start": unit[0], "end": unit[1], "label": unit[2], "text": unit[3]}
    category_order = {name: index for index, name in enumerate(CATEGORIES)}
    raw.sort(key=lambda item: (
        category_order[item[0]], item[1], item[2],
    ))
    differences = [{
        "record_index": record_index,
        "sample_id": sample_id,
        "category": category,
        "gold_units": [convert(unit) for unit in gold],
        "prediction_units": [convert(unit) for unit in prediction],
    } for category, gold, prediction in raw]
    return exact, gold_counter, differences


def evaluate(gold_path: Path, predictions_path: Path) -> dict[str, Any]:
    try:
        gold_rows, malformed_gold = _read_slots(Path(gold_path))
    except ValueError as exc:
        return _result_failure(0, 0, 0, [_issue(None, "$", "gold_read_error", str(exc))])
    try:
        prediction_rows, malformed_predictions = _read_slots(Path(predictions_path))
    except ValueError as exc:
        return _result_failure(len(gold_rows), 0, 0, [_issue(None, "$", "prediction_read_error", str(exc))])
    issues: list[dict[str, Any]] = []
    for index in malformed_gold:
        issues.append(_issue(index, "$", "malformed_gold", "Gold record is not valid JSON"))
    for index in malformed_predictions:
        issues.append(_issue(index, "$", "malformed_prediction", "Prediction record is not valid JSON"))
    if len(gold_rows) != len(prediction_rows):
        issues.append(_issue(None, "$", "record_count_mismatch", "Gold and Predictions record counts differ"))
    valid_records = 0
    all_differences: list[dict[str, Any]] = []
    overall = Counter(tp=0, fp=0, fn=0)
    per_label = {label: Counter(tp=0, fp=0, fn=0) for label in LABELS}
    exact_record_count = 0
    for index in range(min(len(gold_rows), len(prediction_rows))):
        unified_gold = gold_rows[index]
        prediction = prediction_rows[index]
        if unified_gold is None or prediction is None:
            continue
        if not isinstance(unified_gold, dict) or list(unified_gold) != [
            "sample_id", "input", "gold", "public_output", "analysis_units", "source",
        ]:
            issues.append(_issue(index, "$", "invalid_gold_schema", "Gold must be a Unified Prepared v1 record"))
            continue
        outer_sample_id = unified_gold.get("sample_id")
        gold = unified_gold.get("public_output")
        if not isinstance(outer_sample_id, str) or not outer_sample_id or not isinstance(gold, dict):
            issues.append(_issue(index, "$", "invalid_gold_value", "Unified sample_id/public_output is invalid"))
            continue
        if not isinstance(prediction, dict) or set(prediction) != {"sample_id", "text", "annotation"}:
            issues.append(_issue(index, "$", "invalid_prediction_schema", "Prediction record has invalid fields"))
            continue
        if not all(isinstance(gold.get(field), str) and gold[field] for field in ("sample_id", "text", "annotation")):
            issues.append(_issue(index, "$", "invalid_gold_value", "Gold fields must be non-empty strings"))
            continue
        if not all(isinstance(prediction.get(field), str) and prediction[field] for field in ("sample_id", "text", "annotation")):
            issues.append(_issue(index, "$", "invalid_prediction_value", "Prediction fields must be non-empty strings"))
            continue
        if gold["sample_id"] != outer_sample_id:
            issues.append(_issue(index, "$.public_output.sample_id", "gold_sample_id_mismatch", "public_output sample_id differs from Unified sample_id"))
            continue
        if prediction["sample_id"] != outer_sample_id:
            issues.append(_issue(index, "$.sample_id", "sample_id_mismatch", "Prediction sample_id differs from Gold"))
            continue
        if prediction["text"] != gold["text"]:
            issues.append(_issue(index, "$.text", "text_mismatch", "Prediction text differs from Gold"))
            continue
        try:
            gold_units = _parse_annotation(gold["annotation"], gold["text"])
            prediction_units = _parse_annotation(prediction["annotation"], prediction["text"])
        except AnnotationError as exc:
            issues.append(_issue(index, "$.annotation", "annotation_parse_error", str(exc)))
            continue
        valid_records += 1
        exact, gold_counter, differences = _compare_record(
            index, outer_sample_id, gold_units, prediction_units,
        )
        prediction_counter = Counter(_unit_tuple(unit) for unit in prediction_units)
        tp = sum(exact.values())
        fp = sum((prediction_counter - exact).values())
        fn = sum((gold_counter - exact).values())
        overall.update(tp=tp, fp=fp, fn=fn)
        if not differences:
            exact_record_count += 1
        all_differences.extend(differences)
        for unit, count in exact.items():
            per_label[unit[2]]["tp"] += count
        for unit, count in (prediction_counter - exact).items():
            per_label[unit[2]]["fp"] += count
        for unit, count in (gold_counter - exact).items():
            per_label[unit[2]]["fn"] += count
    if issues:
        return _result_failure(len(gold_rows), len(prediction_rows) - len(malformed_predictions), valid_records, issues)
    category_order = {name: index for index, name in enumerate(CATEGORIES)}
    all_differences.sort(key=lambda item: (
        item["record_index"], category_order[item["category"]],
        [_unit_tuple(unit) for unit in item["gold_units"]],
        [_unit_tuple(unit) for unit in item["prediction_units"]],
    ))
    for position, item in enumerate(all_differences, start=1):
        item["difference_id"] = f"difference-{position:06d}"
    # Put the identifier first for stable human-readable output.
    all_differences = [{
        "difference_id": item["difference_id"],
        "record_index": item["record_index"],
        "sample_id": item["sample_id"],
        "category": item["category"],
        "gold_units": item["gold_units"],
        "prediction_units": item["prediction_units"],
    } for item in all_differences]
    totals = {name: int(overall[name]) for name in ("tp", "fp", "fn")}
    summary = _metric(**totals)
    per_label_metrics = {}
    for label in LABELS:
        counts = {name: int(per_label[label][name]) for name in ("tp", "fp", "fn")}
        per_label_metrics[label] = {**counts, **_metric(**counts)}
    error_counts = _empty_error_counts()
    records_with_errors: set[int] = set()
    for item in all_differences:
        error_counts[item["category"]] += 1
        records_with_errors.add(item["record_index"])
    error_counts["records_with_errors"] = len(records_with_errors)
    return {
        "schema_version": RESULT_SCHEMA,
        "expected_records": len(gold_rows),
        "predicted_records": len(prediction_rows),
        "valid_records": valid_records,
        "primary_metric": {"name": "micro_f1", "value": summary["f1"], "higher_is_better": True},
        "metrics": {"precision": summary["precision"], "recall": summary["recall"], "micro_f1": summary["f1"]},
        "counts": totals,
        "per_label_metrics": per_label_metrics,
        "task_metrics": {"exact_match_records": exact_record_count},
        "error_counts": error_counts,
        "differences": all_differences,
        "issues": [],
    }


def self_test() -> dict[str, Any]:
    fixtures = {
        "empty_semantic_prediction": (
            ["empty_semantic_prediction", "task_specific"],
            {"sample_id": "s1", "text": "甲", "annotation": "<PER>甲</PER>"},
            {"sample_id": "s1", "text": "甲", "annotation": "甲"},
            0.0, {"tp": 0, "fp": 0, "fn": 1}, 1,
        ),
        "partial": (
            ["partial"],
            {"sample_id": "s1", "text": "甲乙", "annotation": "<PER>甲</PER><ORG>乙</ORG>"},
            {"sample_id": "s1", "text": "甲乙", "annotation": "<PER>甲</PER>乙"},
            2 / 3, {"tp": 1, "fp": 0, "fn": 1}, 1,
        ),
        "perfect": (
            ["perfect"],
            {"sample_id": "s1", "text": "甲", "annotation": "<PER>甲</PER>"},
            {"sample_id": "s1", "text": "甲", "annotation": "<PER>甲</PER>"},
            1.0, {"tp": 1, "fp": 0, "fn": 0}, 0,
        ),
        "wrong-label": (
            ["task_specific"],
            {"sample_id": "s1", "text": "甲", "annotation": "<PER>甲</PER>"},
            {"sample_id": "s1", "text": "甲", "annotation": "<ORG>甲</ORG>"},
            0.0, {"tp": 0, "fp": 1, "fn": 1}, 1,
        ),
    }
    case_results = []
    errors: list[str] = []
    with tempfile.TemporaryDirectory(prefix="ace-evaluator-self-test-") as temporary:
        root = Path(temporary)
        for case_id in sorted(fixtures):
            coverage, gold, prediction, expected_value, expected_counts, expected_differences = fixtures[case_id]
            gold_path = root / f"{case_id}-gold.jsonl"
            prediction_path = root / f"{case_id}-predictions.jsonl"
            unified_gold = {
                "sample_id": gold["sample_id"],
                "input": {"sample_id": gold["sample_id"], "text": gold["text"]},
                "gold": {"entities": []},
                "public_output": gold,
                "analysis_units": [],
                "source": {"partition": "validation"},
            }
            gold_path.write_text(json.dumps(unified_gold, ensure_ascii=False) + "\n", encoding="utf-8")
            prediction_path.write_text(json.dumps(prediction, ensure_ascii=False) + "\n", encoding="utf-8")
            result = evaluate(gold_path, prediction_path)
            actual_value = result["primary_metric"]["value"]
            actual_counts = result["counts"]
            actual_differences = len(result["differences"])
            passed = (
                math.isclose(float(actual_value), expected_value, abs_tol=1e-12)
                and actual_counts == expected_counts
                and actual_differences == expected_differences
                and result["issues"] == []
            )
            if not passed:
                errors.append(f"case failed: {case_id}")
            case_results.append({
                "case_id": case_id,
                "coverage": sorted(coverage),
                "expected_primary_value": expected_value,
                "actual_primary_value": actual_value,
                "expected_counts": expected_counts,
                "actual_counts": actual_counts,
                "expected_difference_count": expected_differences,
                "actual_difference_count": actual_differences,
                "passed": passed,
            })
    covered = sorted({tag for case in case_results for tag in case["coverage"]})
    return {
        "schema_version": SELF_TEST_SCHEMA,
        "api_version": EVALUATOR_API_VERSION,
        "valid": not errors and all(case["passed"] for case in case_results),
        "primary_metric": {"name": "micro_f1", "higher_is_better": True},
        "covered_cases": covered,
        "case_results": case_results,
        "errors": errors,
    }
