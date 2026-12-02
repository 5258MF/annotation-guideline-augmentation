"""Creator v3 Artifact Registry and frozen v4 stage/role policy."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

try:
    from .annotation_common import atomic_dump_json, load_json, make_report, resolve_relative_path
except ImportError:  # pragma: no cover
    from annotation_common import atomic_dump_json, load_json, make_report, resolve_relative_path

REGISTRY_SCHEMA = "creator-artifact-registry-v3"
REGISTRY_FILE = "artifact_registry.json"
ROLES = {"orchestrator", "rule_inducer", "annotation_runner", "error_analyst"}

ROLE_INPUT_ARTIFACTS: dict[str, set[str]] = {
    "orchestrator": {"dataset_registration", "dataset_validator", "dataset_evaluator", "dataset_task_contract", "normalized_training", "normalized_validation", "validation_input", "mechanical_manifest", "mechanical_setup_report", "induction_dossier", "rule_candidates", "rule_audit", "revision_dossier", "revision_candidates", "revision_audit", "revised_rule_audit", "skill_version", "rule_compilation", "predictions", "validator_report", "execution_receipt", "evaluation_report", "error_report", "version_selection", "frozen_skill", "zip", "build_summary"},
    "rule_inducer": {"dataset_task_contract", "mechanical_manifest", "normalized_training", "rule_audit", "revised_rule_audit", "skill_version"},
    "annotation_runner": {"skill_version", "validation_input", "dataset_validator"},
    "error_analyst": {"validation_input", "predictions", "validator_report", "evaluation_report", "skill_version"},
}
ROLE_OUTPUT_ARTIFACTS: dict[str, set[str]] = {
    "orchestrator": {"dataset_registration", "dataset_validator", "dataset_evaluator", "dataset_task_contract", "normalized_training", "normalized_validation", "validation_input", "mechanical_manifest", "mechanical_setup_report", "predictions", "validator_report", "execution_receipt", "evaluation_report", "version_selection", "frozen_skill", "zip", "build_summary", "skill_version", "rule_compilation", "rule_audit", "revision_audit", "revised_rule_audit"},
    "rule_inducer": {"induction_dossier", "rule_candidates", "revision_dossier", "revision_candidates"},
    "annotation_runner": {"predictions", "validator_report", "execution_receipt"},
    "error_analyst": {"error_report"},
}
STAGE_INPUT_ARTIFACTS: dict[str, set[str]] = {
    "inventory": set(),
    "mechanical_setup": {"dataset_registration", "dataset_validator", "dataset_evaluator", "dataset_task_contract"},
    "rule_induction": {"dataset_task_contract", "mechanical_manifest", "normalized_training"},
    "rule_audit": {"dataset_task_contract", "mechanical_manifest", "normalized_training", "induction_dossier", "rule_candidates"},
    "skill_assembly": {"dataset_task_contract", "mechanical_manifest", "rule_audit", "revised_rule_audit", "dataset_validator"},
    "validation_execution": {"skill_version", "validation_input", "dataset_validator"},
    "validation_evaluation": {"dataset_registration", "dataset_evaluator", "predictions", "validator_report", "execution_receipt"},
    "semantic_error_analysis": {"validation_input", "predictions", "validator_report", "evaluation_report", "skill_version"},
    "revision_induction": {"dataset_task_contract", "mechanical_manifest", "normalized_training", "skill_version", "rule_audit", "revised_rule_audit"},
    "revision_audit": {"dataset_task_contract", "mechanical_manifest", "normalized_training", "revision_dossier", "revision_candidates", "rule_audit", "revised_rule_audit"},
    "finalize": {"evaluation_report", "skill_version", "rule_audit", "revised_rule_audit"},
    "complete": set(),
}
STAGE_OUTPUT_ARTIFACTS: dict[str, set[str]] = {
    "inventory": {"dataset_registration", "dataset_validator", "dataset_evaluator", "dataset_task_contract"},
    "mechanical_setup": {"normalized_training", "normalized_validation", "validation_input", "mechanical_manifest", "mechanical_setup_report"},
    "rule_induction": {"induction_dossier", "rule_candidates"},
    "rule_audit": {"rule_audit"},
    "skill_assembly": {"skill_version", "rule_compilation"},
    "validation_execution": {"predictions", "validator_report", "execution_receipt"},
    "validation_evaluation": {"evaluation_report"},
    "semantic_error_analysis": {"error_report"},
    "revision_induction": {"revision_dossier", "revision_candidates"},
    "revision_audit": {"revision_audit", "revised_rule_audit"},
    "finalize": {"version_selection", "frozen_skill", "zip", "build_summary"},
    "complete": set(),
}
def allowed_inputs(stage: str, role: str | None) -> set[str]:
    return STAGE_INPUT_ARTIFACTS.get(stage, set()) & ROLE_INPUT_ARTIFACTS.get(role or "", set())

def allowed_outputs(stage: str, role: str | None) -> set[str]:
    return STAGE_OUTPUT_ARTIFACTS.get(stage, set()) & ROLE_OUTPUT_ARTIFACTS.get(role or "", set())

def new_registry() -> dict[str, Any]:
    return {"schema_version": REGISTRY_SCHEMA, "next_sequence": 1, "artifacts": []}

def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())

def validate_registry(value: Any, workspace: Path | None = None) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(value, dict):
        return make_report(["artifact registry must be an object"], [])
    if value.get("schema_version") != REGISTRY_SCHEMA:
        errors.append(f"schema_version must be {REGISTRY_SCHEMA}")
    seq = value.get("next_sequence")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        errors.append("next_sequence must be a positive integer")
    artifacts = value.get("artifacts")
    if not isinstance(artifacts, list):
        return make_report(errors + ["artifacts must be an array"], [])
    ids: set[str] = set(); paths: set[str] = set(); versioned: set[tuple[str, int]] = set()
    for i, item in enumerate(artifacts):
        if not isinstance(item, dict):
            errors.append(f"artifacts[{i}] must be an object"); continue
        for field in ("artifact_id", "artifact_type", "path", "producer_stage", "producer_role"):
            if not _text(item.get(field)): errors.append(f"artifacts[{i}].{field} must be non-empty")
        kind, stage, role = item.get("artifact_type"), item.get("producer_stage"), item.get("producer_role")
        if isinstance(kind, str) and isinstance(stage, str) and isinstance(role, str) and kind not in allowed_outputs(stage, role):
            errors.append(f"artifacts[{i}] producer stage/role cannot produce {kind!r}")
        aid = item.get("artifact_id")
        if isinstance(aid, str):
            if aid in ids: errors.append(f"duplicate artifact_id: {aid}")
            ids.add(aid)
        path = item.get("path")
        if isinstance(path, str):
            canonical = path.replace("\\", "/")
            if workspace is not None:
                try:
                    resolved = resolve_relative_path(workspace, path, must_exist=True)
                    canonical = resolved.relative_to(workspace.resolve(strict=True)).as_posix()
                except (OSError, TypeError, ValueError) as exc: errors.append(f"artifacts[{i}].path is invalid: {exc}")
            if canonical in paths: errors.append(f"duplicate artifact path: {path}")
            paths.add(canonical)
        iteration = item.get("iteration", 0)
        if not isinstance(iteration, int) or isinstance(iteration, bool) or iteration < 0: errors.append(f"artifacts[{i}].iteration must be a non-negative integer")
        else:
            key = (kind, iteration)
            if key in versioned: errors.append(f"duplicate {kind} artifact registered for v{iteration}")
            versioned.add(key)
    if isinstance(seq, int) and seq <= len(ids): errors.append("next_sequence must exceed registered artifact count")
    return make_report(errors, [])

def load_registry(workspace: Path) -> dict[str, Any]:
    path = workspace / REGISTRY_FILE
    if not path.is_file():
        value = new_registry(); atomic_dump_json(path, value); return value
    value = load_json(path); report = validate_registry(value, workspace)
    if not report["valid"]: raise ValueError("invalid artifact registry: " + "; ".join(report["errors"]))
    return value

def register_artifacts(workspace: Path, registry: dict[str, Any], descriptors: Iterable[dict[str, Any]], *, stage: str, role: str, iteration: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    report = validate_registry(registry, workspace)
    if not report["valid"]: raise ValueError("invalid artifact registry: " + "; ".join(report["errors"]))
    allowed = allowed_outputs(stage, role); known = {x["path"].replace("\\", "/") for x in registry["artifacts"]}; next_id = registry["next_sequence"]; added = []
    for descriptor in descriptors:
        kind, path = descriptor.get("kind"), descriptor.get("path")
        if kind not in allowed: raise ValueError(f"stage {stage} / role {role} cannot produce artifact type {kind!r}")
        resolved = resolve_relative_path(workspace, path, must_exist=True); relative = resolved.relative_to(workspace.resolve(strict=True)).as_posix()
        if relative in known: raise ValueError(f"artifact path is already registered: {relative}")
        added.append({"artifact_id": f"artifact-{next_id:04d}", "artifact_type": kind, "path": relative, "producer_stage": stage, "producer_role": role, "iteration": iteration}); known.add(relative); next_id += 1
    updated = {"schema_version": REGISTRY_SCHEMA, "next_sequence": next_id, "artifacts": [*registry["artifacts"], *added]}
    final = validate_registry(updated, workspace)
    if not final["valid"]: raise ValueError("new artifact registry is invalid: " + "; ".join(final["errors"]))
    return updated, added

def find_by_type(registry: dict[str, Any], types: Iterable[str]) -> list[dict[str, Any]]:
    wanted = set(types); return [x for x in registry.get("artifacts", []) if x.get("artifact_type") in wanted]

def ids_for_types(registry: dict[str, Any], types: Iterable[str]) -> list[str]:
    return [x["artifact_id"] for x in find_by_type(registry, types)]

def resolve_artifact_ids(workspace: Path, registry: dict[str, Any], artifact_ids: Iterable[str]) -> list[Path]:
    by_id = {x["artifact_id"]: x for x in registry.get("artifacts", [])}; result = []
    for aid in artifact_ids:
        if aid not in by_id: raise ValueError(f"unknown artifact_id: {aid}")
        result.append(resolve_relative_path(workspace, by_id[aid]["path"], must_exist=True))
    return result

def persist_registry(workspace: Path, registry: dict[str, Any]) -> None:
    report = validate_registry(registry, workspace)
    if not report["valid"]: raise ValueError("cannot persist invalid artifact registry: " + "; ".join(report["errors"]))
    atomic_dump_json(workspace / REGISTRY_FILE, registry)
