"""Registry-authoritative Skill version selection with independent replay."""

from __future__ import annotations

import argparse
import json
import math
import tempfile
from pathlib import Path
from typing import Any

try:
    from .annotation_common import dump_json, load_json, resolve_relative_path
except ImportError:
    from annotation_common import dump_json, load_json, resolve_relative_path


MINIMUM_IMPROVEMENT = 0.01

DETERMINISTIC_EVALUATION_FIELDS = (
    "schema_version", "partition", "skill_version", "valid_run",
    "expected_records", "predicted_records", "valid_records",
    "validator_passed", "scored_after_validator", "predictions_frozen",
    "primary_metric", "metrics", "counts", "per_label_metrics", "task_metrics",
    "error_counts", "semantic_errors", "issues",
)


def _canonical_value(value: Any) -> Any:
    """Return the deterministic comparison form for an evaluation value."""
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("evaluation report contains a non-finite float")
        rounded = round(value, 12)
        return 0.0 if rounded == 0 else rounded
    if isinstance(value, list):
        return [_canonical_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _canonical_value(value[key]) for key in sorted(value)}
    return value


def normalize_evaluation_report(report: Any) -> dict[str, Any]:
    """Project a report to deterministic Schema fields only."""
    if not isinstance(report, dict):
        raise ValueError("evaluation report must be an object")
    return _canonical_value({
        key: report[key]
        for key in DETERMINISTIC_EVALUATION_FIELDS
        if key in report
    })


def validate_evaluation_report(
    report: Any,
    *,
    skill_version: str,
    expected_records: int | None = None,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(report, dict):
        return ["evaluation report must be an object"]
    required = {
        "schema_version", "partition", "skill_version", "valid_run",
        "expected_records", "predicted_records", "valid_records",
        "primary_metric", "metrics", "issues", "validator_passed",
        "scored_after_validator", "predictions_frozen",
    }
    missing = sorted(required - set(report))
    if missing:
        errors.append(f"evaluation report missing: {', '.join(missing)}")
    if report.get("schema_version") != "creator-evaluation-v1":
        errors.append("schema_version must be creator-evaluation-v1")
    if report.get("partition") != "validation":
        errors.append("partition must be validation")
    if report.get("skill_version") != skill_version:
        errors.append(f"skill_version must be {skill_version}")
    for field in ("validator_passed", "scored_after_validator", "predictions_frozen"):
        if not isinstance(report.get(field), bool):
            errors.append(f"{field} must be boolean")
    if report.get("valid_run") is True:
        if report.get("validator_passed") is not True:
            errors.append("valid evaluation requires validator_passed=true")
        if report.get("scored_after_validator") is not True:
            errors.append("valid evaluation must occur after Validator success")
        if report.get("predictions_frozen") is not True:
            errors.append("valid evaluation requires frozen predictions")
    if report.get("scored_after_validator") is True and report.get("validator_passed") is not True:
        errors.append("Gold scoring cannot precede Validator success")
    if report.get("scored_after_validator") is True and report.get("predictions_frozen") is not True:
        errors.append("Gold scoring requires frozen predictions")
    if not isinstance(report.get("valid_run"), bool):
        errors.append("valid_run must be boolean")
    for field in ("expected_records", "predicted_records", "valid_records"):
        value = report.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            errors.append(f"{field} must be a non-negative integer")
    if expected_records is not None and report.get("expected_records") != expected_records:
        errors.append("expected_records does not match the frozen Validation partition")
    if report.get("valid_run") is True and all(
        isinstance(report.get(field), int) and not isinstance(report.get(field), bool)
        for field in ("expected_records", "predicted_records", "valid_records")
    ) and not (report["expected_records"] == report["predicted_records"] == report["valid_records"]):
        errors.append("valid run requires expected, predicted, and valid counts to be equal")

    metric = report.get("primary_metric")
    if not isinstance(metric, dict):
        errors.append("primary_metric must be an object")
    else:
        if not isinstance(metric.get("name"), str) or not metric.get("name", "").strip():
            errors.append("primary_metric.name must be a non-empty string")
        if metric.get("higher_is_better") is not True:
            errors.append("primary_metric.higher_is_better must be true")
        value = metric.get("value")
        if report.get("valid_run") is True:
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(value)
                or not 0 <= float(value) <= 1
            ):
                errors.append("valid run requires primary_metric.value in [0, 1]")
        elif value is not None and (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or not 0 <= float(value) <= 1
        ):
            errors.append("invalid run metric must be null or a finite number in [0, 1]")
    if not isinstance(report.get("metrics"), dict):
        errors.append("metrics must be an object")
    elif isinstance(metric, dict) and isinstance(metric.get("name"), str):
        name = metric.get("name")
        try:
            metric_value = _canonical_value(metric.get("value"))
            report_metric_value = _canonical_value(report["metrics"].get(name)) if name in report["metrics"] else None
        except ValueError as exc:
            errors.append(str(exc))
            metric_value = report_metric_value = object()
        if name not in report["metrics"] or report_metric_value != metric_value:
            errors.append("metrics must contain the primary metric with the same value")
    if not isinstance(report.get("issues"), list):
        errors.append("issues must be an array")
    if report.get("valid_run") is False and report.get("issues") == []:
        errors.append("invalid run must explain at least one issue")
    try:
        normalize_evaluation_report(report)
    except (TypeError, ValueError) as exc:
        errors.append(f"evaluation report deterministic fields are invalid: {exc}")
    return errors


def _trailing_history(state: dict[str, Any], *, stage: str, index: int, label: str) -> None:
    stages = state.get("completed_stages")
    tail = stages[-1] if isinstance(stages, list) and stages and isinstance(stages[-1], dict) else None
    if not isinstance(tail, dict) or tail.get("stage") != stage or tail.get("iteration") != index:
        raise ValueError(f"missing legal {stage}->finalize history for the {label}")


def select_best_from_registry(workspace: Path) -> dict[str, Any]:
    """Select the best scored version using only Build State + Artifact Registry,
    independently replaying the fixed Validation shard closure and Dataset
    Evaluator for every registered scored version."""
    try:
        from .artifact_registry import load_registry
        from .build_state import validate_state
        from .evaluator_harness import run_plugin_evaluation_from_unified
        from .formal_audit_authority import resolve_formal_audit_for_iteration, resolve_registered_artifact_for_iteration
        from .validation_sharding import replay_registered_sharded_version, validation_terminal_status
    except ImportError:  # pragma: no cover
        from artifact_registry import load_registry
        from build_state import validate_state
        from evaluator_harness import run_plugin_evaluation_from_unified
        from formal_audit_authority import resolve_formal_audit_for_iteration, resolve_registered_artifact_for_iteration
        from validation_sharding import replay_registered_sharded_version, validation_terminal_status

    root = Path(workspace).resolve(strict=True)
    state = load_json(root / "build_state.json"); state_report = validate_state(state)
    if not state_report["valid"]: raise ValueError("invalid build state: " + "; ".join(state_report["errors"]))
    registry = load_registry(root)
    current = state["iteration"]["current"]

    def entries(kind: str) -> dict[int, dict[str, Any]]:
        found: dict[int, dict[str, Any]] = {}
        for item in registry.get("artifacts", []):
            if isinstance(item, dict) and item.get("artifact_type") == kind:
                index = item.get("iteration")
                if not isinstance(index, int) or isinstance(index, bool) or index < 0:
                    raise ValueError(f"registered {kind} artifact has an invalid iteration")
                if index in found: raise ValueError(f"multiple {kind} artifacts are registered for v{index}")
                found[index] = item
        return found

    def pointer(kind: str, *, directory: bool = False) -> Path:
        aid = state.get("artifacts", {}).get(kind)
        match = next((item for item in registry.get("artifacts", []) if isinstance(item, dict) and item.get("artifact_id") == aid), None)
        if not isinstance(match, dict): raise ValueError(f"registered {kind} is required for independent replay")
        path = resolve_relative_path(root, match.get("path"), must_exist=True)
        if path.is_symlink() or (directory and not path.is_dir()) or (not directory and not path.is_file()):
            raise ValueError(f"registered {kind} path is invalid")
        return path

    def unified_validation_source() -> Path:
        registration = load_json(pointer("dataset_registration"))
        try:
            supplied = Path(registration["partitions"]["validation"]["path"])
        except (KeyError, TypeError) as exc:
            raise ValueError("registered dataset_registration lacks its validation partition") from exc
        if not supplied.is_absolute() or supplied.is_symlink() or not supplied.is_file():
            raise ValueError("registered validation partition must be an absolute non-symlink regular file")
        return supplied.resolve(strict=True)

    evaluator_plugin = pointer("dataset_evaluator")
    unified = unified_validation_source()

    skills = entries("skill_version"); evaluations = entries("evaluation_report")
    evidence = {kind: entries(kind) for kind in ("predictions", "validator_report", "execution_receipt")}
    registered_validator = pointer("dataset_validator")
    canonical_harness = Path(__file__).with_name("validator_harness.py")
    versions: list[dict[str, Any]] = []; scored = []; normalized_by_index: dict[int, dict[str, Any]] = {}
    metric_names: set[str] = set(); previous_best: float | None = None
    for index in range(current + 1):
        name = f"v{index}"
        resolve_registered_artifact_for_iteration(root, registry, "skill_version", index, path_kind="directory")
        skill_entry = skills.get(index)
        if skill_entry is None: raise ValueError(f"{name} has no registered skill_version artifact")
        skill_dir = resolve_relative_path(root, skill_entry["path"], must_exist=True)
        if skill_dir.is_symlink() or not skill_dir.is_dir(): raise ValueError(f"{name} registered skill_version path is invalid")
        present_evidence = {kind for kind, mapping in evidence.items() if index in mapping}
        evaluation_entry = evaluations.get(index)
        if present_evidence != set(evidence):
            if index != current or present_evidence or evaluation_entry is not None:
                missing = sorted(set(evidence) - present_evidence)
                raise ValueError(f"{name} has an incomplete registered Validation evidence set: {missing}")
            terminal = validation_terminal_status(root, state, registry, iteration=index)
            if not terminal["valid"] or terminal.get("status") != "no_progress":
                raise ValueError(f"{name} has no merged Validation evidence and does not have replayable shard no-progress")
            _trailing_history(state, stage="validation_execution", index=index, label="unscored trailing version")
            versions.append({"version": name, "valid_run": False, "value": None, "improvement_over_previous_best": None, "validation_report": None})
            continue
        for kind in evidence:
            resolve_registered_artifact_for_iteration(root, registry, kind, index)
        predictions_path = resolve_relative_path(root, evidence["predictions"][index]["path"], must_exist=True)
        validator_report_path = resolve_relative_path(root, evidence["validator_report"][index]["path"], must_exist=True)
        receipt_path = resolve_relative_path(root, evidence["execution_receipt"][index]["path"], must_exist=True)

        plugin = skill_dir / "scripts" / "dataset_validator.py"
        if plugin.read_bytes() != registered_validator.read_bytes():
            raise ValueError(f"{name} Skill dataset_validator.py differs from the registered Dataset Validator")
        if (skill_dir / "scripts" / "validate_output.py").read_bytes() != canonical_harness.read_bytes():
            raise ValueError(f"{name} Skill validate_output.py differs from the Creator canonical Harness")
        formal_audit, _audit_id, _audit_path = resolve_formal_audit_for_iteration(root, registry, index)
        replay = replay_registered_sharded_version(
            root, state, registry, iteration=index, predictions=predictions_path,
            validator_report=validator_report_path, execution_receipt=receipt_path,
        )

        valid_run = False; report_value = None; delta = None; evaluation_path = None
        if evaluation_entry is not None:
            evaluation_path = evaluation_entry["path"]
            value = load_json(root / evaluation_path)
            errors_ = validate_evaluation_report(value, skill_version=name)
            if errors_: raise ValueError(f"invalid {name} evaluation report: {'; '.join(errors_)}")
            workflow = replay["counts"]
            expected_evaluation, _eval_code = run_plugin_evaluation_from_unified(evaluator_plugin, unified, predictions_path, name, workflow)
            if value != expected_evaluation:
                raise ValueError(f"{name} Evaluation report differs from independent Evaluator Harness rerun")
            normalized = normalize_evaluation_report(value); normalized_by_index[index] = normalized
            valid_run = normalized.get("valid_run") is True
            if valid_run:
                metric = normalized["primary_metric"]; metric_names.add(metric["name"])
                numeric = float(metric["value"])
                delta = None if previous_best is None else round(numeric - previous_best, 12)
                if previous_best is None or numeric > previous_best: previous_best = numeric
                scored.append((numeric, -index, normalized, skill_entry))
                report_value = metric.get("value")
            elif index != current:
                raise ValueError(f"invalid Evaluation at historical {name}; only the trailing version may remain unscored")
            else:
                _trailing_history(state, stage="validation_evaluation", index=index, label="failed trailing Evaluation")
        else:
            raise ValueError(f"{name} has Validator-passed merged predictions but no registered evaluation_report")
        versions.append({
            "version": name,
            "valid_run": valid_run,
            "value": report_value,
            "improvement_over_previous_best": delta,
            "validation_report": evaluation_path,
        })
    if not scored: raise ValueError("no valid Skill version is available in the Artifact Registry")
    if len(metric_names) > 1: raise ValueError("all valid iterations must use the same primary metric")
    if current >= 2:
        v0, v1 = normalized_by_index.get(0), normalized_by_index.get(1)
        if v0 is None or v1 is None or v0.get("valid_run") is not True or v1.get("valid_run") is not True:
            raise ValueError("v2 is not allowed when v0 or v1 is invalid")
        improvement = float(v1["primary_metric"]["value"]) - float(v0["primary_metric"]["value"])
        if improvement + 1e-12 < MINIMUM_IMPROVEMENT:
            raise ValueError("v2 is allowed only when v1 improves the previous best by at least 0.01")
        if len(v1.get("semantic_errors", [])) == 0:
            raise ValueError("v2 is not allowed after a perfect v1 Evaluation")
    value, negative_index, normalized, skill_entry = max(scored, key=lambda item: (item[0], item[1]))
    selected_name = f"v{-negative_index}"
    selected_value = value
    iteration_facts = state["iteration"]
    if iteration_facts.get("best_version") != selected_name:
        raise ValueError("State best_version differs from the independently replayed selection")
    state_metric = iteration_facts.get("best_metric")
    if (
        not isinstance(state_metric, (int, float))
        or isinstance(state_metric, bool)
        or round(float(state_metric), 12) != round(float(selected_value), 12)
    ):
        raise ValueError("State best_metric differs from the independently replayed selection")
    if iteration_facts.get("metric_name") != normalized["primary_metric"]["name"]:
        raise ValueError("State metric_name differs from the independently replayed selection")
    try:
        from .build_annotation_skill import build_annotation_skill, snapshot_tree
    except ImportError:  # pragma: no cover
        from build_annotation_skill import build_annotation_skill, snapshot_tree
    selected_index = -negative_index
    selected_skill_entry = entries("skill_version").get(selected_index)
    if selected_skill_entry is None: raise ValueError(f"v{selected_index} has no registered skill_version artifact")
    selected_skill_dir = resolve_relative_path(root, selected_skill_entry["path"], must_exist=True)
    compilation_entry, compilation_path = resolve_registered_artifact_for_iteration(root, registry, "rule_compilation", selected_index)
    rebuild_contract = load_json(pointer("dataset_task_contract"))
    rebuild_manifest = load_json(pointer("mechanical_manifest"))
    selected_audit, _selected_audit_id, _selected_audit_path = resolve_formal_audit_for_iteration(root, registry, selected_index)
    with tempfile.TemporaryDirectory() as rebuild_temp:
        rebuilt_dir = Path(rebuild_temp) / "skill"
        rebuild_receipt = build_annotation_skill(rebuild_contract, rebuild_manifest, selected_audit, registered_validator, canonical_harness, rebuilt_dir)
        if snapshot_tree(rebuilt_dir) != snapshot_tree(selected_skill_dir):
            raise ValueError(f"{name} Skill tree differs from a deterministic rebuild from its own provenance")
        if load_json(compilation_path) != rebuild_receipt:
            raise ValueError(f"{name} registered rule_compilation differs from the rebuild receipt")
    return {
        "schema_version": "creator-version-selection-v1",
        "selection_basis": "best valid validation metric from the Artifact Registry; exact ties choose the earlier version",
        "minimum_improvement": MINIMUM_IMPROVEMENT,
        "primary_metric": {"name": normalized["primary_metric"]["name"], "higher_is_better": True},
        "versions_compared": versions,
        "selected_version": selected_name,
        "selected_value": selected_value,
        "selected_skill_path": skill_entry["path"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Registry-authoritative Skill version selection")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = select_best_from_registry(args.workspace)
        if args.output:
            dump_json(args.output, result)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        parser.exit(1, f"version operation failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
