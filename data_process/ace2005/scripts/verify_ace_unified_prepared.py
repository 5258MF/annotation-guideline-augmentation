"""Independently verify ACE Unified Prepared v1 against accepted rich data."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Iterable


SPLITS = ("training", "validation", "test")
FIELDS = ("sample_id", "input", "gold", "public_output", "analysis_units", "source")
LABELS = frozenset({"PER", "ORG", "GPE", "LOC", "FAC", "VEH", "WEA"})
EXPECTED_RECORDS = {"training": 4841, "validation": 1086, "test": 1070}
EXPECTED_TARGETS = {"training": 23830, "validation": 5354, "test": 5135}
EXPECTED_NEGATIVES = {"training": 338, "validation": 81, "test": 81}
TAG = re.compile(r"</?([A-Z]+)>")


class VerificationError(RuntimeError):
    pass


def compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def read_jsonl(path: Path, *, unified: bool = False) -> tuple[bytes, list[dict[str, Any]]]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf") or b"\r" in raw or not raw.endswith(b"\n"):
        raise VerificationError(f"invalid UTF-8/LF JSONL framing: {path}")
    rows: list[dict[str, Any]] = []
    for number, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line:
            raise VerificationError(f"blank JSONL line: {path}:{number}")
        try:
            decoded = line.decode("utf-8")
            row = json.loads(decoded)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise VerificationError(f"malformed JSONL: {path}:{number}: {exc}") from exc
        if not isinstance(row, dict):
            raise VerificationError(f"record is not an object: {path}:{number}")
        if unified:
            if list(row) != list(FIELDS):
                raise VerificationError(f"Unified field order mismatch: {path}:{number}")
            if compact(row) != decoded:
                raise VerificationError(f"Unified serialization mismatch: {path}:{number}")
        rows.append(row)
    return raw, rows


def parse_inline(annotation: str) -> tuple[str, list[dict[str, Any]]]:
    plain: list[str] = []
    spans: list[dict[str, Any]] = []
    active: tuple[str, int] | None = None
    cursor = 0
    while cursor < len(annotation):
        if annotation[cursor] != "<":
            if annotation[cursor] == ">":
                raise VerificationError("literal > in annotation")
            plain.append(annotation[cursor])
            cursor += 1
            continue
        match = TAG.match(annotation, cursor)
        if match is None or match.group(1) not in LABELS:
            raise VerificationError("malformed or unknown inline tag")
        token, label = match.group(0), match.group(1)
        if token.startswith("</"):
            if active is None or active[0] != label or active[1] == len(plain):
                raise VerificationError("invalid inline closing tag")
            spans.append({"label": label, "text": "".join(plain[active[1]:]), "start": active[1], "end": len(plain)})
            active = None
        else:
            if active is not None:
                raise VerificationError("nested inline tag")
            active = (label, len(plain))
        cursor = match.end()
    if active is not None:
        raise VerificationError("unclosed inline tag")
    return "".join(plain), spans


def expected_unit(entity: Any, text: str, sample_id: str) -> dict[str, Any]:
    if not isinstance(entity, dict):
        raise VerificationError(f"non-object rich entity: {sample_id}")
    unit = {"label": entity.get("label"), "text": entity.get("text"), "start": entity.get("start"), "end": entity.get("end")}
    if unit["label"] not in LABELS or not isinstance(unit["text"], str) or not unit["text"]:
        raise VerificationError(f"invalid rich entity: {sample_id}")
    if any(not isinstance(unit[key], int) or isinstance(unit[key], bool) for key in ("start", "end")):
        raise VerificationError(f"invalid rich offsets: {sample_id}")
    if text[unit["start"]:unit["end"]] != unit["text"]:
        raise VerificationError(f"rich slice mismatch: {sample_id}")
    return unit


def expected_row(rich: dict[str, Any], split: str) -> dict[str, Any]:
    sample_id = rich["sample_id"]
    text = rich["text"]
    units = [expected_unit(item, text, sample_id) for item in rich["entities"]]
    return {
        "sample_id": sample_id,
        "input": {"sample_id": sample_id, "text": text},
        "gold": {"entities": [dict(item) for item in units]},
        "public_output": {"sample_id": sample_id, "text": text, "annotation": rich["annotation"]},
        "analysis_units": [dict(item) for item in units],
        "source": {"partition": split, "doc_id": rich["doc_id"], "genre": rich["genre"], "sentence_index": rich["sentence_index"]},
    }


def verify(rich_dir: Path, unified_dir: Path, report_path: Path, builder: Path) -> dict[str, Any]:
    all_ids: set[str] = set()
    docs: dict[str, set[str]] = {}
    counts: Counter[str] = Counter()
    targets: Counter[str] = Counter()
    negatives: Counter[str] = Counter()
    for split in SPLITS:
        _, rich_rows = read_jsonl(rich_dir / f"{split}.jsonl")
        _, actual = read_jsonl(unified_dir / f"{split}.jsonl", unified=True)
        expected = [expected_row(row, split) for row in rich_rows if row["text"].strip() != ""]
        if actual != expected:
            raise VerificationError(f"Unified projection/order mismatch: {split}")
        counts[split] = len(actual)
        docs[split] = {row["source"]["doc_id"] for row in actual}
        for row in actual:
            sample_id = row["sample_id"]
            if sample_id in all_ids:
                raise VerificationError(f"duplicate cross-partition sample_id: {sample_id}")
            all_ids.add(sample_id)
            if row["source"]["partition"] != split:
                raise VerificationError(f"partition mismatch: {sample_id}")
            plain, spans = parse_inline(row["public_output"]["annotation"])
            if plain != row["input"]["text"] or row["public_output"]["text"] != plain:
                raise VerificationError(f"public output text mismatch: {sample_id}")
            if spans != row["gold"]["entities"] or spans != row["analysis_units"]:
                raise VerificationError(f"Gold projection mismatch: {sample_id}")
            targets[split] += len(spans)
            if not spans:
                negatives[split] += 1
    if dict(counts) != EXPECTED_RECORDS or dict(targets) != EXPECTED_TARGETS or dict(negatives) != EXPECTED_NEGATIVES:
        raise VerificationError("frozen ACE profile mismatch")
    for index, left in enumerate(SPLITS):
        for right in SPLITS[index + 1:]:
            if docs[left] & docs[right]:
                raise VerificationError(f"document leakage: {left}/{right}")
    readme = (unified_dir / "README.md").read_bytes()
    if readme.startswith(b"\xef\xbb\xbf") or b"\r" in readme or not readme.endswith(b"\n"):
        raise VerificationError("README encoding/framing mismatch")
    with tempfile.TemporaryDirectory(prefix="ace-unified-verify-") as name:
        root = Path(name)
        completed = subprocess.run(
            [sys.executable, str(builder), "--rich-dir", str(rich_dir), "--output-dir", str(root / "out"), "--report", str(root / "report.json")],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        if completed.returncode != 0:
            raise VerificationError(f"deterministic regeneration failed: {completed.stderr}")
        for filename in ("README.md", "training.jsonl", "validation.jsonl", "test.jsonl"):
            if (root / "out" / filename).read_bytes() != (unified_dir / filename).read_bytes():
                raise VerificationError(f"byte regeneration mismatch: {filename}")
    report = {
        "schema_version": "ace2005-unified-prepared-verification-report-v1",
        "status": "ACCEPTED",
        "records": dict(counts),
        "recognition_targets": dict(targets),
        "meaningful_negatives": dict(negatives),
        "checks": {
            "six_field_contract": True,
            "public_output_gold_analysis_consistent": True,
            "sample_identity_conserved": True,
            "document_leakage": 0,
            "deterministic_regeneration": "PASS",
            "test_registered": False,
        },
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes((compact(report) + "\n").encode("utf-8"))
    return report


def defaults() -> tuple[Path, Path, Path, Path]:
    root = Path(__file__).resolve().parents[3]
    return (
        root / "datasets" / "ace2005_chinese_head_entity_mentions",
        root / "trial-data" / "ace2005-chinese-head-entity-mentions-unified-v1",
        root / "data_process" / "ace2005" / "reports" / "unified_prepared_verification_report.json",
        root / "data_process" / "ace2005" / "scripts" / "build_ace_unified_prepared.py",
    )


def main(argv: Iterable[str] | None = None) -> int:
    rich, unified, report, builder = defaults()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rich-dir", type=Path, default=rich)
    parser.add_argument("--unified-dir", type=Path, default=unified)
    parser.add_argument("--report", type=Path, default=report)
    parser.add_argument("--builder", type=Path, default=builder)
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        result = verify(args.rich_dir.resolve(), args.unified_dir.resolve(), args.report.resolve(), args.builder.resolve())
    except (VerificationError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"ACE Unified verification failed: {exc}", file=sys.stderr)
        return 2
    print(compact(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
