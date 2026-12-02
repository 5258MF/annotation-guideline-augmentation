"""Build ACE 2005 Chinese Unified Prepared Contract v1 records from rich data."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterable


SPLITS = ("training", "validation", "test")
TOP_LEVEL_FIELDS = ("sample_id", "input", "gold", "public_output", "analysis_units", "source")
EXPECTED_RICH = {"training": 4970, "validation": 1122, "test": 1104}
EXPECTED_RECORDS = {"training": 4841, "validation": 1086, "test": 1070}
EXPECTED_EXCLUDED = {"training": 129, "validation": 36, "test": 34}
EXPECTED_NEGATIVES = {"training": 338, "validation": 81, "test": 81}
EXPECTED_TARGETS = {"training": 23830, "validation": 5354, "test": 5135}
OUTPUT_RELATIVE = "trial-data/ace2005-chinese-head-entity-mentions-unified-v1"
REPORT_SCHEMA = "ace2005-unified-prepared-build-report-v1"


class BuildError(RuntimeError):
    pass


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise BuildError(f"UTF-8 BOM is not allowed: {path}")
    if b"\r" in raw or not raw.endswith(b"\n"):
        raise BuildError(f"JSONL must use LF and end with one LF: {path}")
    records: list[dict[str, Any]] = []
    for line_number, raw_line in enumerate(raw.split(b"\n")[:-1], start=1):
        if not raw_line:
            raise BuildError(f"blank JSONL line: {path}:{line_number}")
        try:
            value = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BuildError(f"invalid JSONL: {path}:{line_number}: {exc}") from exc
        if not isinstance(value, dict):
            raise BuildError(f"record must be an object: {path}:{line_number}")
        records.append(value)
    return records


def positioned_entities(record: dict[str, Any]) -> list[dict[str, Any]]:
    text = record.get("text")
    entities = record.get("entities")
    if not isinstance(text, str) or not isinstance(entities, list):
        raise BuildError(f"invalid rich text/entities: {record.get('sample_id')}")
    output: list[dict[str, Any]] = []
    for entity in entities:
        if not isinstance(entity, dict):
            raise BuildError(f"rich entity must be an object: {record.get('sample_id')}")
        unit = {
            "label": entity.get("label"),
            "text": entity.get("text"),
            "start": entity.get("start"),
            "end": entity.get("end"),
        }
        if not isinstance(unit["label"], str) or not isinstance(unit["text"], str) or not unit["text"]:
            raise BuildError(f"invalid rich entity label/text: {record.get('sample_id')}")
        if any(not isinstance(unit[key], int) or isinstance(unit[key], bool) for key in ("start", "end")):
            raise BuildError(f"invalid rich entity offsets: {record.get('sample_id')}")
        if not 0 <= unit["start"] < unit["end"] <= len(text):
            raise BuildError(f"out-of-range rich entity: {record.get('sample_id')}")
        if text[unit["start"]:unit["end"]] != unit["text"]:
            raise BuildError(f"rich entity slice mismatch: {record.get('sample_id')}")
        output.append(unit)
    return output


def project_record(record: dict[str, Any], split: str) -> dict[str, Any] | None:
    sample_id = record.get("sample_id")
    text = record.get("text")
    annotation = record.get("annotation")
    if not isinstance(sample_id, str) or not sample_id or not isinstance(text, str) or not isinstance(annotation, str):
        raise BuildError("rich record has invalid sample_id/text/annotation")
    if record.get("split") != split:
        raise BuildError(f"rich split mismatch: {sample_id}")
    if text.strip() == "":
        if record.get("entities") or annotation != text:
            raise BuildError(f"whitespace-only rich record contains Gold: {sample_id}")
        return None
    units = positioned_entities(record)
    return {
        "sample_id": sample_id,
        "input": {"sample_id": sample_id, "text": text},
        "gold": {"entities": [dict(unit) for unit in units]},
        "public_output": {"sample_id": sample_id, "text": text, "annotation": annotation},
        "analysis_units": [dict(unit) for unit in units],
        "source": {
            "partition": split,
            "doc_id": record.get("doc_id"),
            "genre": record.get("genre"),
            "sentence_index": record.get("sentence_index"),
        },
    }


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    payload = ("\n".join(compact_json(record) for record in records) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def readme() -> str:
    return """# ACE 2005 Chinese Head Entity Mentions — Unified Prepared v1

Each JSONL row follows the six-field Unified Prepared Contract v1. `input` is
the Gold-free Validator/Runner input. `public_output` is the sole scoring Gold
projection. `gold` and `analysis_units` are equivalent positioned projections
with distinct semantic roles. Only non-whitespace rich sentences are retained;
sample IDs, document splits, and sentence numbering are unchanged.

Creator runs may register only `training.jsonl` and `validation.jsonl`.
`test.jsonl` remains user-side and must not enter Creator workflow state.
"""


def build(rich_dir: Path, output_dir: Path, report_path: Path, *, enforce_profile: bool = True) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    excluded: Counter[str] = Counter()
    negatives: Counter[str] = Counter()
    targets: Counter[str] = Counter()
    rich_counts: Counter[str] = Counter()
    all_ids: set[str] = set()
    for split in SPLITS:
        rich = read_jsonl(rich_dir / f"{split}.jsonl")
        rich_counts[split] = len(rich)
        output: list[dict[str, Any]] = []
        for record in rich:
            projected = project_record(record, split)
            if projected is None:
                excluded[split] += 1
                continue
            sample_id = projected["sample_id"]
            if sample_id in all_ids:
                raise BuildError(f"duplicate cross-partition sample_id: {sample_id}")
            all_ids.add(sample_id)
            if list(projected) != list(TOP_LEVEL_FIELDS):
                raise BuildError("internal top-level field order error")
            unit_count = len(projected["analysis_units"])
            targets[split] += unit_count
            if unit_count == 0:
                negatives[split] += 1
            output.append(projected)
        counts[split] = len(output)
        write_jsonl(output_dir / f"{split}.jsonl", output)
    (output_dir / "README.md").write_bytes(readme().encode("utf-8"))
    if enforce_profile:
        for actual, expected, label in (
            (dict(rich_counts), EXPECTED_RICH, "rich counts"),
            (dict(counts), EXPECTED_RECORDS, "record counts"),
            (dict(excluded), EXPECTED_EXCLUDED, "excluded counts"),
            (dict(negatives), EXPECTED_NEGATIVES, "negative counts"),
            (dict(targets), EXPECTED_TARGETS, "target counts"),
        ):
            if actual != expected:
                raise BuildError(f"{label} mismatch: {actual!r} != {expected!r}")
    report = {
        "schema_version": REPORT_SCHEMA,
        "status": "generated",
        "rich_records": dict(rich_counts),
        "unified_records": dict(counts),
        "excluded_whitespace": dict(excluded),
        "meaningful_negatives": dict(negatives),
        "recognition_targets": dict(targets),
        "sample_ids_renumbered": False,
        "test_registered": False,
        "hash_bookkeeping_used": False,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes((compact_json(report) + "\n").encode("utf-8"))
    return report


def defaults() -> tuple[Path, Path, Path]:
    root = Path(__file__).resolve().parents[3]
    return (
        root / "datasets" / "ace2005_chinese_head_entity_mentions",
        root / OUTPUT_RELATIVE,
        root / "data_process" / "ace2005" / "reports" / "unified_prepared_build_report.json",
    )


def main(argv: Iterable[str] | None = None) -> int:
    rich, output, report = defaults()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rich-dir", type=Path, default=rich)
    parser.add_argument("--output-dir", type=Path, default=output)
    parser.add_argument("--report", type=Path, default=report)
    parser.add_argument("--no-enforce-profile", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        result = build(args.rich_dir.resolve(), args.output_dir.resolve(), args.report.resolve(), enforce_profile=not args.no_enforce_profile)
    except (BuildError, OSError, ValueError) as exc:
        print(f"ACE Unified build failed: {exc}", file=sys.stderr)
        return 2
    print(compact_json(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
