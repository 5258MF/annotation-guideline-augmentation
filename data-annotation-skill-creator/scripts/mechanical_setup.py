"""Run the fixed five-input mechanical setup gate.

This module deliberately knows only the Unified envelope and Task Contract DSL.
Dataset semantics remain in the external Validator/Evaluator plugins.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable

try:
    from .annotation_common import atomic_dump_json, load_json
    from .evaluator_contract import run_dataset_evaluator_self_test, validate_dataset_evaluator_source
    from .load_unified_prepared import load_prepared, validate_partition
    from .register_datasets import validate_registration
    from .task_contract import TaskContractError, validate_records, validate_task_contract
    from .validator_contract import run_dataset_validator_self_test, validate_dataset_validator_source
except ImportError:  # pragma: no cover
    from annotation_common import atomic_dump_json, load_json
    from evaluator_contract import run_dataset_evaluator_self_test, validate_dataset_evaluator_source
    from load_unified_prepared import load_prepared, validate_partition
    from register_datasets import validate_registration
    from task_contract import TaskContractError, validate_records, validate_task_contract
    from validator_contract import run_dataset_validator_self_test, validate_dataset_validator_source

SCHEMA = "creator-mechanical-manifest-v1"
REPORT_SCHEMA = "creator-mechanical-setup-report-v1"


class MechanicalSetupError(RuntimeError):
    pass


def _regular(path: Path, label: str) -> Path:
    supplied = Path(path)
    if supplied.is_symlink():
        raise MechanicalSetupError(f"{label} must not be a symlink")
    try:
        resolved = supplied.resolve(strict=True)
    except OSError as exc:
        raise MechanicalSetupError(f"{label} is unavailable: {exc}") from exc
    if not resolved.is_file() or resolved.is_symlink():
        raise MechanicalSetupError(f"{label} must be a regular file")
    return resolved


def _write_jsonl(path: Path, rows: Iterable[Any]) -> None:
    payload = "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n" for row in rows)
    path.write_text(payload, encoding="utf-8", newline="\n")


def _workspace_output(root: Path, candidate: Path, label: str) -> Path:
    supplied = Path(candidate)
    if supplied.is_symlink():
        raise MechanicalSetupError(f"{label} output must not be a symlink")
    resolved = (supplied if supplied.is_absolute() else root / supplied).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise MechanicalSetupError(f"{label} output must stay inside workspace") from exc
    return resolved


def _validator_runtime(plugin: Path, input_rows: list[dict[str, Any]], output_rows: list[dict[str, Any]], harness: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="creator-mechanical-validator-") as directory:
        root = Path(directory)
        shutil.copyfile(plugin, root / "dataset_validator.py")
        shutil.copyfile(harness, root / "validate_output.py")
        input_path, predictions_path, report_path = root / "input.jsonl", root / "predictions.jsonl", root / "report.json"
        _write_jsonl(input_path, input_rows); _write_jsonl(predictions_path, output_rows)
        completed = subprocess.run([sys.executable, "-B", "validate_output.py", "--input", str(input_path), "--predictions", str(predictions_path), "--report", str(report_path)], cwd=root, capture_output=True, text=True, encoding="utf-8", check=False, timeout=180)
        if completed.returncode != 0:
            raise MechanicalSetupError(f"Validator runtime failed with exit {completed.returncode}: {completed.stderr.strip() or completed.stdout.strip()}")
        if completed.stdout or completed.stderr:
            raise MechanicalSetupError("successful Validator runtime must have empty stdout/stderr")
        return json.loads(report_path.read_text(encoding="utf-8"))


def _evaluator_nonperfect_conformance(validator_path: Path, evaluator_path: Path, rows: list[dict[str, Any]], contract: dict[str, Any], validator_harness: Path) -> dict[str, Any]:
    """Round 4.3.3.1 Pre-AI infrastructure conformance.

    Non-perfect Predictions are derived purely from the Task Contract's own
    declared ``source_units`` authority (deep-copy → empty array →
    ``reconstruct_public_output``); no dataset-specific branch or field name
    exists here.  The predictions must pass the real Validator once and then
    the real Evaluator twice with canonical deep-equal reports.
    """
    from .task_contract import TaskContractError, empty_declared_source_units, reconstruct_public_output, resolve_pointer

    units_pointer = contract["output_representation"]["source_units"]["path"]
    prediction_rows: list[dict[str, Any]] = []
    available = False
    for index, row in enumerate(rows):
        record = {"input": row["input"], "gold": row["gold"], "public_output": row["public_output"]}
        try:
            units = resolve_pointer(record["gold"], units_pointer)
        except TaskContractError as exc:
            raise MechanicalSetupError(f"record {index} source_units pointer does not resolve: {exc}") from exc
        if not isinstance(units, list):
            raise MechanicalSetupError(f"record {index} declared source_units must be an array")
        if units:
            available = True
        try:
            prediction_rows.append(reconstruct_public_output(empty_declared_source_units(record, contract), contract))
        except TaskContractError as exc:
            raise MechanicalSetupError(f"record {index} cannot rebuild a legal public output with emptied source_units: {exc}") from exc
    facts: dict[str, Any] = {"available": available, "valid": True, "errors": [], "primary_value": None, "semantic_error_count": None, "runs_deep_equal": None}
    if not available:
        return facts
    inputs = [row["input"] for row in rows]
    validator_report = _validator_runtime(validator_path, inputs, prediction_rows, validator_harness)
    frozen_counts = validator_report.get("counts") if isinstance(validator_report.get("counts"), dict) else {}
    # Frozen Validator result → Evaluator workflow counts: the Evaluator's
    # predicted_records corresponds to the Validator's parsed_records.
    expected_records, predicted_records, valid_records = (
        frozen_counts.get("expected_records"),
        frozen_counts.get("parsed_records"),
        frozen_counts.get("valid_records"),
    )
    if not all(isinstance(c, int) and c >= 0 for c in (expected_records, predicted_records, valid_records)):
        raise MechanicalSetupError("Validator runtime did not produce a usable frozen record-count triple")
    evaluator_harness = Path(__file__).with_name("evaluator_harness.py")
    with tempfile.TemporaryDirectory(prefix="creator-mechanical-nonperfect-") as directory:
        root = Path(directory)
        shutil.copyfile(evaluator_path, root / "dataset_evaluator.py")
        shutil.copyfile(evaluator_harness, root / "evaluate_output.py")
        _write_jsonl(root / "gold.jsonl", rows)
        _write_jsonl(root / "predictions.jsonl", prediction_rows)

        def run_once(tag: int) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [
                    sys.executable, "-B", "evaluate_output.py",
                    "--plugin", str(root / "dataset_evaluator.py"),
                    "--gold", str(root / "gold.jsonl"),
                    "--predictions", str(root / "predictions.jsonl"),
                    "--skill-version", "mechanical-setup-nonperfect",
                    "--expected-records", str(expected_records),
                    "--predicted-records", str(predicted_records),
                    "--valid-records", str(valid_records),
                    "--report", str(root / f"report-{tag}.json"),
                ],
                cwd=root, capture_output=True, text=True, encoding="utf-8", check=False, timeout=600,
            )

        runs = [run_once(1), run_once(2)]
        for tag, completed in enumerate(runs, 1):
            if completed.returncode != 0:
                errors_list = facts["errors"]
                errors_list.append(f"Evaluator run {tag} exited {completed.returncode}: {(completed.stderr or completed.stdout).strip()[:200]}")
        if facts["errors"]:
            facts["valid"] = False
            return facts
        report_one = json.loads((root / "report-1.json").read_text(encoding="utf-8"))
        report_two = json.loads((root / "report-2.json").read_text(encoding="utf-8"))
    canonical_one = json.dumps(report_one, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    canonical_two = json.dumps(report_two, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    facts["runs_deep_equal"] = canonical_one == canonical_two
    if not facts["runs_deep_equal"]:
        facts["errors"].append("repeated Evaluator runs must produce canonical deep-equal reports")
    primary = report_one.get("primary_metric")
    value = primary.get("value") if isinstance(primary, dict) else None
    facts["primary_value"] = value
    semantic_errors = report_one.get("semantic_errors")
    facts["semantic_error_count"] = len(semantic_errors) if isinstance(semantic_errors, list) else None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        facts["errors"].append("non-perfect Evaluator report must carry a numeric primary_metric.value")
    elif not 0.0 <= float(value) < 1.0:
        facts["errors"].append(f"non-perfect run must score strictly below 1.0, got {value}")
    if not isinstance(semantic_errors, list) or not semantic_errors:
        facts["errors"].append("non-perfect run must surface at least one semantic error")
    if facts["errors"]:
        facts["valid"] = False
    return facts


def run_setup(*, workspace: Path, registration: Path, contract_path: Path, validator: Path, evaluator: Path, normalized_training: Path, normalized_validation: Path, validation_input: Path, loader_report: Path, manifest_path: Path, setup_report: Path) -> dict[str, Any]:
    root = workspace.resolve(strict=True)
    contract = load_json(_regular(contract_path, "dataset_task_contract"))
    contract_report = validate_task_contract(contract)
    if not contract_report["valid"]:
        raise MechanicalSetupError("invalid Dataset Task Contract: " + "; ".join(contract_report["errors"]))
    validator_path, evaluator_path = _regular(validator, "dataset_validator"), _regular(evaluator, "dataset_evaluator")
    v_source_errors = validate_dataset_validator_source(validator_path)
    e_source_errors = validate_dataset_evaluator_source(evaluator_path)
    if v_source_errors: raise MechanicalSetupError("dataset_validator contract failed: " + "; ".join(v_source_errors))
    if e_source_errors: raise MechanicalSetupError("dataset_evaluator contract failed: " + "; ".join(e_source_errors))
    v_self = run_dataset_validator_self_test(validator_path)
    e_self = run_dataset_evaluator_self_test(evaluator_path)
    if not v_self["valid"]: raise MechanicalSetupError("dataset_validator self-test failed: " + "; ".join(v_self["errors"]))
    if not e_self["valid"]: raise MechanicalSetupError("dataset_evaluator self-test failed: " + "; ".join(e_self["errors"]))
    # Validate the registered source partitions against the Task Contract
    # before the Loader is allowed to create any normalized outputs.  This
    # preserves the fixed "all checks, then commit" boundary for the complete
    # five-input setup rather than only for the envelope loader.
    registration_value = load_json(_regular(registration, "dataset_registration"))
    registration_errors = validate_registration(registration_value)
    if registration_errors:
        raise MechanicalSetupError("invalid dataset_registration: " + "; ".join(registration_errors))
    registered_inputs = registration_value.get("inputs")
    if not isinstance(registered_inputs, dict) or set(registered_inputs) != {"dataset_validator", "dataset_evaluator", "dataset_task_contract"}:
        raise MechanicalSetupError("dataset_registration must register dataset_validator, dataset_evaluator and dataset_task_contract")
    expected_inputs = {"dataset_validator": validator_path, "dataset_evaluator": evaluator_path, "dataset_task_contract": _regular(contract_path, "dataset_task_contract")}
    for name, expected in expected_inputs.items():
        descriptor = registered_inputs.get(name)
        if not isinstance(descriptor, dict) or not isinstance(descriptor.get("path"), str):
            raise MechanicalSetupError(f"dataset_registration.inputs.{name} is invalid")
        if _regular(Path(descriptor["path"]), f"registered {name}") != expected:
            raise MechanicalSetupError(f"registered {name} does not match the supplied five-input path")
    partitions = registration_value.get("partitions") if isinstance(registration_value, dict) else None
    if not isinstance(partitions, dict):
        raise MechanicalSetupError("dataset_registration.partitions is invalid")
    source_rows: dict[str, list[dict[str, Any]]] = {}
    for partition in ("training", "validation"):
        item = partitions.get(partition)
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise MechanicalSetupError(f"dataset_registration is missing {partition} path")
        raw_path = _regular(Path(item["path"]), f"registered {partition}")
        _, rows = validate_partition(raw_path, partition)
        source_rows[partition] = rows
        source_report = validate_records(rows, contract, partition=partition)
        if not source_report["valid"]:
            raise MechanicalSetupError(f"registered {partition} Task Contract validation failed: " + "; ".join(source_report["errors"][:10]))
    if {row["sample_id"] for row in source_rows["training"]} & {row["sample_id"] for row in source_rows["validation"]}:
        raise MechanicalSetupError("Training/Validation sample IDs overlap")
    loader = load_prepared(root, registration, normalized_training, normalized_validation, validation_input, loader_report)
    training_raw, training_rows = validate_partition(root / normalized_training if not normalized_training.is_absolute() else normalized_training, "training")
    validation_raw, validation_rows = validate_partition(root / normalized_validation if not normalized_validation.is_absolute() else normalized_validation, "validation")
    for partition, rows in (("training", training_rows), ("validation", validation_rows)):
        report = validate_records(rows, contract, partition=partition)
        if not report["valid"]: raise MechanicalSetupError(f"{partition} Task Contract validation failed: " + "; ".join(report["errors"][:10]))
    training_ids = {row["sample_id"] for row in training_rows}; validation_ids = {row["sample_id"] for row in validation_rows}
    if training_ids & validation_ids: raise MechanicalSetupError("Training/Validation sample IDs overlap")
    harness = Path(__file__).with_name("validator_harness.py")
    validator_runtime: dict[str, Any] = {}
    for partition, rows in (("training", training_rows), ("validation", validation_rows)):
        validator_runtime[partition] = _validator_runtime(validator_path, [row["input"] for row in rows], [row["public_output"] for row in rows], harness)
    subset_start = 1 if len(validation_rows) > 1 else 0
    subset_count = min(3, len(validation_rows) - subset_start)
    validation_subset = validation_rows[subset_start:subset_start + subset_count]
    if not validation_subset:
        raise MechanicalSetupError("Validation subset conformance requires at least one record")
    validator_subset_runtime = _validator_runtime(
        validator_path,
        [row["input"] for row in validation_subset],
        [row["public_output"] for row in validation_subset],
        harness,
    )
    subset_counts = validator_subset_runtime.get("counts") if isinstance(validator_subset_runtime, dict) else None
    expected_subset_counts = {"expected_records": subset_count, "parsed_records": subset_count, "valid_records": subset_count}
    if subset_counts != expected_subset_counts:
        raise MechanicalSetupError("dataset_validator is not subset-compatible: interior Validation subset counts differ from the current input subset")
    nonperfect_runtime: dict[str, Any] = {}
    for partition, rows in (("training", training_rows), ("validation", validation_rows)):
        nonperfect_runtime[partition] = _evaluator_nonperfect_conformance(validator_path, evaluator_path, rows, contract, harness)
        if not nonperfect_runtime[partition]["valid"]:
            raise MechanicalSetupError(f"{partition} evaluator non-perfect conformance failed: " + "; ".join(nonperfect_runtime[partition]["errors"]))
    manifest = {
        "schema_version": SCHEMA,
        "contract": "creator-dataset-task-contract-v1",
        "prepared_contract": "creator-unified-prepared-v1-jsonl",
        "task": {
            "dataset_id": contract["dataset_id"],
            "task_id": contract["task_id"],
            "targets": contract["targets"],
            "record_fields": contract["record_fields"],
            "analysis_units": contract["analysis_units"],
        },
        "query_capabilities": {
            "schema_version": "creator-training-query-v3",
            "populations": ["records", "analysis_units"],
            "fields": contract["query_fields"],
            "operations": contract["query_operations"],
            "comparators": ["contains", "eq", "exists", "gt", "gte", "in", "lt", "lte", "ne"],
            "record_unit_quantifiers": ["any", "none"],
            "source": "training_only",
        },
        "record_counts": {"training": len(training_rows), "validation": len(validation_rows)},
        "checks": {
            "contract_valid": True, "typed_fields_valid": True, "output_reconstruction_valid": True,
            "sample_ids_unique_and_disjoint": True, "loader_byte_copy": True,
            "validation_input_projection": True, "validator_source_valid": True,
            "evaluator_source_valid": True, "validator_self_test": True, "evaluator_self_test": True,
            "validator_runtime_training": True, "validator_runtime_validation": True,
            "validator_runtime_validation_subset": True,
            "evaluator_nonperfect_training": True, "evaluator_nonperfect_validation": True,
            "test_read": False,
        },
    }
    report = {"schema_version": REPORT_SCHEMA, "valid": True, "errors": [], "warnings": [], "contract": manifest["contract"], "record_counts": manifest["record_counts"], "checks": manifest["checks"], "validator_runtime_counts": {p: r.get("counts") for p, r in validator_runtime.items()}, "validator_subset_runtime": {"start_index": subset_start, "record_count": subset_count, "counts": subset_counts}, "evaluator_nonperfect": {p: {"available": r["available"], "primary_value": r["primary_value"], "semantic_error_count": r["semantic_error_count"], "runs_deep_equal": r["runs_deep_equal"]} for p, r in nonperfect_runtime.items()}}
    atomic_dump_json(_workspace_output(root, manifest_path, "mechanical manifest"), manifest)
    atomic_dump_json(_workspace_output(root, setup_report, "mechanical setup report"), report)
    return report


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True); parser.add_argument("--registration", type=Path, required=True); parser.add_argument("--task-contract", type=Path, required=True); parser.add_argument("--validator", type=Path, required=True); parser.add_argument("--evaluator", type=Path, required=True); parser.add_argument("--normalized-training", type=Path, required=True); parser.add_argument("--normalized-validation", type=Path, required=True); parser.add_argument("--validation-input", type=Path, required=True); parser.add_argument("--loader-report", type=Path, required=True); parser.add_argument("--manifest", type=Path, required=True); parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        report = run_setup(workspace=args.workspace, registration=args.registration, contract_path=args.task_contract, validator=args.validator, evaluator=args.evaluator, normalized_training=args.normalized_training, normalized_validation=args.normalized_validation, validation_input=args.validation_input, loader_report=args.loader_report, manifest_path=args.manifest, setup_report=args.report)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError, MechanicalSetupError) as exc:
        print(f"mechanical setup failed: {exc}", file=sys.stderr); return 2
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":"))); return 0


if __name__ == "__main__": raise SystemExit(main())
