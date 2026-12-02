"""Validate and byte-copy Unified Prepared v1 Training and Validation data."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Iterable


CONTRACT = "creator-unified-prepared-v1-jsonl"
REPORT_SCHEMA = "creator-unified-prepared-loader-report-v1"
FIELDS = ("sample_id", "input", "gold", "public_output", "analysis_units", "source")
PARTITIONS = ("training", "validation")


class LoaderError(RuntimeError):
    pass


def compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant is forbidden: {value}")


def validate_partition(path: Path, partition: str) -> tuple[bytes, list[dict[str, Any]]]:
    supplied = Path(path)
    if supplied.is_symlink():
        raise LoaderError(f"{partition} Prepared path must not be a symlink")
    try:
        resolved = supplied.resolve(strict=True)
    except OSError as exc:
        raise LoaderError(f"{partition} Prepared path is unavailable: {exc}") from exc
    if not resolved.is_file() or resolved.is_symlink():
        raise LoaderError(f"{partition} Prepared path must be a regular file")
    raw = resolved.read_bytes()
    if not raw:
        raise LoaderError(f"{partition} Prepared file must not be empty")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise LoaderError(f"{partition} Prepared file must not contain a UTF-8 BOM")
    if b"\r" in raw:
        raise LoaderError(f"{partition} Prepared file must use LF only")
    if not raw.endswith(b"\n") or raw.endswith(b"\n\n"):
        raise LoaderError(f"{partition} Prepared file must end with exactly one LF")
    records: list[dict[str, Any]] = []
    identifiers: set[str] = set()
    for line_number, raw_line in enumerate(raw.split(b"\n")[:-1], start=1):
        if not raw_line:
            raise LoaderError(f"{partition} Prepared contains a blank line at {line_number}")
        try:
            decoded = raw_line.decode("utf-8")
            record = json.loads(decoded, parse_constant=_reject_constant)
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise LoaderError(f"{partition} Prepared line {line_number} is invalid JSON: {exc}") from exc
        if not isinstance(record, dict):
            raise LoaderError(f"{partition} Prepared line {line_number} must be an object")
        if list(record) != list(FIELDS):
            raise LoaderError(
                f"{partition} Prepared line {line_number} must contain exactly the ordered fields {list(FIELDS)}"
            )
        try:
            canonical = compact(record)
        except (TypeError, ValueError) as exc:
            raise LoaderError(f"{partition} Prepared line {line_number} is not serializable: {exc}") from exc
        if canonical != decoded:
            raise LoaderError(f"{partition} Prepared line {line_number} violates deterministic JSON serialization")
        sample_id = record["sample_id"]
        if not isinstance(sample_id, str) or not sample_id.strip():
            raise LoaderError(f"{partition} Prepared line {line_number}.sample_id must be non-empty")
        if sample_id in identifiers:
            raise LoaderError(f"duplicate {partition} sample_id: {sample_id}")
        identifiers.add(sample_id)
        for field in ("input", "gold", "public_output", "source"):
            if not isinstance(record[field], dict):
                raise LoaderError(f"{partition} Prepared line {line_number}.{field} must be an object")
        units = record["analysis_units"]
        if not isinstance(units, list) or not all(isinstance(item, dict) for item in units):
            raise LoaderError(f"{partition} Prepared line {line_number}.analysis_units must be an object array")
        if record["source"].get("partition") != partition:
            raise LoaderError(f"{partition} Prepared line {line_number}.source.partition mismatch")
        records.append(record)
    return raw, records


def _registration_paths(registration_path: Path) -> dict[str, Path]:
    try:
        registration = json.loads(registration_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise LoaderError(f"cannot read dataset registration: {exc}") from exc
    if not isinstance(registration, dict) or registration.get("schema_version") != "creator-dataset-registration-v2":
        raise LoaderError("dataset registration schema is invalid")
    partitions = registration.get("partitions")
    if not isinstance(partitions, dict) or set(partitions) != set(PARTITIONS):
        raise LoaderError("dataset registration must contain exactly Training and Validation")
    paths: dict[str, Path] = {}
    for partition in PARTITIONS:
        entry = partitions.get(partition)
        if not isinstance(entry, dict) or entry.get("kind") != "file":
            raise LoaderError(f"registered {partition} Unified Prepared input must be a file")
        value = entry.get("path")
        if not isinstance(value, str) or not value.strip():
            raise LoaderError(f"registered {partition} path is invalid")
        path = Path(value)
        if not path.is_absolute():
            raise LoaderError(f"registered {partition} path must be absolute")
        paths[partition] = path
    return paths


def _workspace_output(workspace: Path, candidate: Path) -> Path:
    root = workspace.resolve(strict=True)
    supplied = candidate if candidate.is_absolute() else root / candidate
    if supplied.is_symlink():
        raise LoaderError("Loader output path must not be a symlink")
    resolved = supplied.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise LoaderError("Loader output path resolves outside workspace") from exc
    return resolved


def _commit_bytes(outputs: dict[Path, bytes]) -> None:
    staged: dict[Path, Path] = {}
    backups: dict[Path, bytes | None] = {}
    try:
        for target, payload in outputs.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.name}.unified.tmp")
            temporary.write_bytes(payload)
            staged[target] = temporary
            backups[target] = target.read_bytes() if target.is_file() else None
        committed: list[Path] = []
        try:
            for target, temporary in staged.items():
                os.replace(temporary, target)
                committed.append(target)
        except OSError:
            for target in reversed(committed):
                previous = backups[target]
                if previous is None:
                    target.unlink(missing_ok=True)
                else:
                    restore = target.with_name(f".{target.name}.restore.tmp")
                    restore.write_bytes(previous)
                    os.replace(restore, target)
            raise
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)


def load_prepared(
    workspace: Path,
    registration_path: Path,
    normalized_training: Path,
    normalized_validation: Path,
    validation_input: Path,
    report_path: Path,
) -> dict[str, Any]:
    root = workspace.resolve(strict=True)
    registration = registration_path if registration_path.is_absolute() else root / registration_path
    source_paths = _registration_paths(registration.resolve(strict=True))
    training_raw, training_records = validate_partition(source_paths["training"], "training")
    validation_raw, validation_records = validate_partition(source_paths["validation"], "validation")
    training_ids = {record["sample_id"] for record in training_records}
    validation_ids = {record["sample_id"] for record in validation_records}
    overlap = training_ids & validation_ids
    if overlap:
        raise LoaderError(f"Training/Validation sample IDs overlap: {sorted(overlap)[0]}")
    validation_input_raw = (
        "\n".join(compact(record["input"]) for record in validation_records) + "\n"
    ).encode("utf-8")
    normalized_training_target = _workspace_output(root, normalized_training)
    normalized_validation_target = _workspace_output(root, normalized_validation)
    validation_input_target = _workspace_output(root, validation_input)
    report_target = _workspace_output(root, report_path)
    output_paths = (
        normalized_training_target,
        normalized_validation_target,
        validation_input_target,
        report_target,
    )
    if len(set(output_paths)) != len(output_paths):
        raise LoaderError("Loader output paths must be distinct")
    source_resolved = {source_paths[partition].resolve(strict=True) for partition in PARTITIONS}
    if any(path in source_resolved for path in output_paths):
        raise LoaderError("Loader output paths must not overwrite registered Prepared inputs")
    targets = {
        normalized_training_target: training_raw,
        normalized_validation_target: validation_raw,
        validation_input_target: validation_input_raw,
    }
    report = {
        "schema_version": REPORT_SCHEMA,
        "valid": True,
        "errors": [],
        "warnings": [],
        "contract": CONTRACT,
        "record_counts": {"training": len(training_records), "validation": len(validation_records)},
        "checks": {
            "six_field_envelope": True,
            "deterministic_serialization": True,
            "partition_identity": True,
            "sample_ids_unique_and_disjoint": True,
            "normalized_training_byte_copy": True,
            "normalized_validation_byte_copy": True,
            "validation_input_is_input_projection": True,
            "test_read": False,
        },
    }
    targets[report_target] = (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _commit_bytes(targets)
    return report


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--registration", type=Path, required=True)
    parser.add_argument("--normalized-training", type=Path, required=True)
    parser.add_argument("--normalized-validation", type=Path, required=True)
    parser.add_argument("--validation-input", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        result = load_prepared(
            args.workspace, args.registration, args.normalized_training,
            args.normalized_validation, args.validation_input, args.report,
        )
    except (LoaderError, OSError, ValueError) as exc:
        print(f"Unified Prepared load failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
