"""Deterministic authority for ordinary semantic-stage handoffs.

The handoff tree is fully reconstructable from authoritative Build State,
Artifact Registry and registered semantic inputs. Creation and Stage admission
use this one authority; the current AI framework performs the actual subagent
delegation through its own native mechanism.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

try:
    from .annotation_common import load_json, resolve_relative_path
    from .artifact_registry import allowed_inputs, allowed_outputs
    from .error_report import ERROR_FIELDS, PATTERN_FIELDS, REQUEST_FIELDS, TOP_FIELDS, project_revision_handoff
    from .execution_receipt import ATTEMPT_FIELDS, FIELDS as EXECUTION_RECEIPT_FIELDS
    from .formal_audit_authority import resolve_current_formal_audit
    from .path_integrity import lexical_workspace_path, require_directory_chain
    from .semantic_stage_contract import (
        DELEGATION_CONTRACT,
        SCHEMA_HANDOFF,
        build_execution_context,
        build_role_execution_clis,
        render_output_contract,
        stage_output_paths,
        stage_result_path,
        validate_handoff_manifest_exact,
    )
except ImportError:  # pragma: no cover
    from annotation_common import load_json, resolve_relative_path
    from artifact_registry import allowed_inputs, allowed_outputs
    from error_report import ERROR_FIELDS, PATTERN_FIELDS, REQUEST_FIELDS, TOP_FIELDS, project_revision_handoff
    from execution_receipt import ATTEMPT_FIELDS, FIELDS as EXECUTION_RECEIPT_FIELDS
    from formal_audit_authority import resolve_current_formal_audit
    from path_integrity import lexical_workspace_path, require_directory_chain
    from semantic_stage_contract import (
        DELEGATION_CONTRACT,
        SCHEMA_HANDOFF,
        build_execution_context,
        build_role_execution_clis,
        render_output_contract,
        stage_output_paths,
        stage_result_path,
        validate_handoff_manifest_exact,
    )


SEMANTIC_STAGE_ROLES = {
    "rule_induction": "rule_inducer",
    "semantic_error_analysis": "error_analyst",
    "revision_induction": "rule_inducer",
}
AGENT_FILES = {
    "rule_inducer": "annotation-rule-inducer.md",
    "annotation_runner": "annotation-runner.md",
    "error_analyst": "error-analyst.md",
}


def _schema_lines(stage: str) -> list[str]:
    try:
        from .semantic_induction import CANDIDATE_FIELDS as INITIAL_CANDIDATE_FIELDS, CANDIDATE_RULE_SCHEMA, CONDITION_FIELDS, DOSSIER_FIELDS as INDUCTION_DOSSIER_FIELDS, EXAMPLE_FIELDS, SEMANTIC_DOSSIER_SCHEMA
        from .revision_dossier import DOSSIER_FIELDS as REVISION_DOSSIER_FIELDS, EVIDENCE_FIELDS, NO_PUBLISHABLE_FINDING_FIELDS, SCHEMA as REVISION_DOSSIER_SCHEMA
        from .revision_reducer import CANDIDATE_FIELDS as REVISION_CANDIDATE_FIELDS, CANDIDATE_PROPOSAL_FIELDS
    except ImportError:  # pragma: no cover
        from semantic_induction import CANDIDATE_FIELDS as INITIAL_CANDIDATE_FIELDS, CANDIDATE_RULE_SCHEMA, CONDITION_FIELDS, DOSSIER_FIELDS as INDUCTION_DOSSIER_FIELDS, EXAMPLE_FIELDS, SEMANTIC_DOSSIER_SCHEMA
        from revision_dossier import DOSSIER_FIELDS as REVISION_DOSSIER_FIELDS, EVIDENCE_FIELDS, NO_PUBLISHABLE_FINDING_FIELDS, SCHEMA as REVISION_DOSSIER_SCHEMA
        from revision_reducer import CANDIDATE_FIELDS as REVISION_CANDIDATE_FIELDS, CANDIDATE_PROPOSAL_FIELDS

    def fields(values: set[str]) -> str:
        return ", ".join(f"`{item}`" for item in sorted(values))

    if stage == "rule_induction":
        return [
            f"- `induction_dossier`: `{SEMANTIC_DOSSIER_SCHEMA}` top-level exact fields: {fields(INDUCTION_DOSSIER_FIELDS)}.",
            f"- `rule_candidates`: `{CANDIDATE_RULE_SCHEMA}` top-level exact fields: `schema_version`, `rules`; each rule exact fields: {fields(INITIAL_CANDIDATE_FIELDS)}.",
            f"- each `decision_conditions` row exact fields: {fields(CONDITION_FIELDS)}; each `representative_examples` row exact fields: {fields(EXAMPLE_FIELDS)}.",
        ]
    if stage == "semantic_error_analysis":
        return [
            f"- `error_report` top-level exact fields: {fields(TOP_FIELDS)}.",
            f"- each `errors` row exact fields: {fields(ERROR_FIELDS)}.",
            f"- each `patterns` row exact fields: {fields(PATTERN_FIELDS)}.",
            f"- each `training_investigation_requests` row exact fields: {fields(REQUEST_FIELDS)}.",
        ]
    if stage == "revision_induction":
        return [
            f"- `revision_dossier`: `{REVISION_DOSSIER_SCHEMA}` top-level exact fields: {fields(REVISION_DOSSIER_FIELDS)}.",
            f"- each `training_evidence` row exact fields: {fields(EVIDENCE_FIELDS)}.",
            f"- each `no_publishable_revision_findings` row exact fields: {fields(NO_PUBLISHABLE_FINDING_FIELDS)}; this is structured evidence-backed closure, never free text.",
            f"- `revision_candidates` top-level exact fields: `schema_version`, `candidates`; each candidate exact fields: {fields(REVISION_CANDIDATE_FIELDS)}.",
            f"- each add/replace `candidate` proposal exact fields: {fields(CANDIDATE_PROPOSAL_FIELDS)}; use the same semantic-specification shape as initial induction.",
        ]
    return []


def deterministic_handoff_id(build_id: str, stage: str, iteration: int, role: str) -> str:
    import hashlib
    if not all(isinstance(value, str) and value for value in (build_id, stage, role)):
        raise ValueError("handoff identity requires non-empty build_id, stage and role")
    if stage not in SEMANTIC_STAGE_ROLES or role != SEMANTIC_STAGE_ROLES[stage]:
        raise ValueError("stage/role is not a stage-handoff semantic role")
    if not isinstance(iteration, int) or isinstance(iteration, bool) or iteration not in {0, 1, 2}:
        raise ValueError("handoff iteration must be 0, 1 or 2")
    payload = json.dumps([build_id, stage, iteration, role], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "handoff-" + hashlib.sha256(payload).hexdigest()[:32]


def build_stage_binding(*, build_id: str, stage: str, iteration: int, role: str) -> dict[str, Any]:
    return {
        "kind": "stage_handoff", "stage": stage, "iteration": iteration, "role": role,
        "handoff_id": deterministic_handoff_id(build_id, stage, iteration, role),
    }


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _current_inputs(state: dict[str, Any], registry: dict[str, Any], role: str, stage: str) -> list[dict[str, Any]]:
    allowed = allowed_inputs(stage, role)
    current_ids = set(state.get("artifacts", {}).values())
    return sorted([
        {"artifact_id": item["artifact_id"], "artifact_type": item["artifact_type"], "path": item["path"]}
        for item in registry.get("artifacts", [])
        if item.get("artifact_id") in current_ids and item.get("artifact_type") in allowed
    ], key=lambda item: item["artifact_id"])


def _registered_resources(_root: Path, _state: dict[str, Any], _registry: dict[str, Any], _stage: str, _role: str) -> list[str]:
    return []


def build_expected_semantic_handoff(
    root: Path,
    state: dict[str, Any],
    registry: dict[str, Any],
    *,
    execution_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root = Path(root).resolve(strict=True)
    stage = state.get("current_stage"); role = state.get("next_role")
    iteration = state.get("iteration", {}).get("current")
    if stage not in SEMANTIC_STAGE_ROLES or role != SEMANTIC_STAGE_ROLES[stage]:
        raise ValueError("current stage is not an ordinary semantic handoff stage")
    inputs = _current_inputs(state, registry, role, stage)
    if stage == "revision_induction":
        try:
            _audit, audit_id, _audit_path = resolve_current_formal_audit(root, state=state, registry=registry)
        except ValueError as exc:
            raise ValueError(f"revision_induction requires current Formal Audit authority: {exc}") from exc
        audit_entry = next((item for item in registry.get("artifacts", []) if item.get("artifact_id") == audit_id), None)
        if not isinstance(audit_entry, dict):
            raise ValueError("revision_induction current Formal Audit registry entry is missing")
        inputs = sorted(
            [item for item in inputs if item.get("artifact_type") not in {"rule_audit", "revised_rule_audit"}] + [
                {"artifact_id": audit_entry["artifact_id"], "artifact_type": audit_entry["artifact_type"], "path": audit_entry["path"]}
            ], key=lambda item: item["artifact_id"],
        )
    binding = build_stage_binding(build_id=state["build_id"], stage=stage, iteration=iteration, role=role)
    from .subagent_delegation import delegation_scratch, stage_delegation_id

    delegation_id = stage_delegation_id(stage, iteration, role)
    scratch_absolute = str(delegation_scratch(root, delegation_id))
    workspace_absolute = str(root)
    handoff_absolute = str(root / f"handoffs/{stage}-v{iteration}")
    creator_root = Path(__file__).resolve().parents[1]
    python = str(Path(__import__("sys").executable))
    if execution_context is None:
        # Round 4.3.3.3.1 §6-2: the structured CLI contracts (or null) are the
        # single Query/Validator authority; the Build regenerates them and the
        # runtime must match byte-for-byte.
        query_cli, validator_cli = build_role_execution_clis(
            python=python,
            creator_root=creator_root,
            stage=stage,
            role=role,
            iteration=iteration,
            workspace_absolute=workspace_absolute,
            scratch_directory_absolute=scratch_absolute,
            delegation_id=delegation_id,
        )
        execution_context = build_execution_context(
            workspace_absolute=workspace_absolute,
            handoff_directory_absolute=handoff_absolute,
            scratch_directory_absolute=scratch_absolute,
            delegation_id=delegation_id,
            query_cli=query_cli,
            validator_cli=validator_cli,
        )
    stage_result = stage_result_path(stage, iteration)
    result_contract = {
        "schema_version": "creator-stage-result-v1",
        "stage_result_path": stage_result,
        "reserved_fields": ["gate_facts"],
        "self_check_argv": [
            python,
            "-B",
            str(creator_root / "scripts" / "validate_stage_output.py"),
            "--workspace",
            workspace_absolute,
            "--result",
            str(root / stage_result),
        ],
    }
    run_local = ["revision_diagnostics.json"] if stage == "revision_induction" else []
    registered = _registered_resources(root, state, registry, stage, role)
    manifest = {
        "schema_version": SCHEMA_HANDOFF,
        "build_id": state["build_id"], "stage": stage, "role": role, "iteration": iteration,
        "handoff_id": binding["handoff_id"],
        "artifact_access_policy": {
            "input_artifact_types": sorted(allowed_inputs(stage, role)),
            "output_artifact_types": sorted(allowed_outputs(stage, role)),
        },
        "allowed_artifacts": inputs,
        "registered_source_resources": registered,
        "run_local_resources": run_local,
        "delegation_contract": dict(DELEGATION_CONTRACT),
        "result_contract": dict(result_contract),
        "execution_context": dict(execution_context),
        "artifact_outputs": {kind: path for kind, path in stage_output_paths(stage, iteration).items() if kind in allowed_outputs(stage, role)},
    }
    manifest_errors = validate_handoff_manifest_exact(
        manifest,
        stage=stage,
        role=role,
        iteration=iteration,
        allowed_artifacts=inputs,
        registered_source_resources=registered,
        run_local_resources=run_local,
    )
    if manifest_errors:
        raise ValueError("input_manifest.json failed exact semantic handoff validation: " + "; ".join(manifest_errors))
    output_contract = render_output_contract(
        result_contract=manifest["result_contract"],
        artifact_outputs=manifest["artifact_outputs"],
        stage=stage,
        iteration=iteration,
        schema_lines=_schema_lines(stage),
    )
    agent_path = Path(__file__).resolve().parents[1] / "agents" / AGENT_FILES[role]
    instructions = agent_path.read_text(encoding="utf-8")
    task = _ordinary_task_text(stage, stage_result, execution_context, instructions)
    files = {"input_manifest.json": _json_bytes(manifest), "TASK.md": task.encode("utf-8"), "references/output_contract.md": output_contract.encode("utf-8")}
    if stage == "revision_induction":
        error_id = state.get("artifacts", {}).get("error_report")
        error_entry = next((item for item in registry.get("artifacts", []) if item.get("artifact_id") == error_id), None)
        if not isinstance(error_entry, dict):
            raise ValueError("revision_induction requires an orchestrator-owned Error Report")
        error_path = resolve_relative_path(root, error_entry.get("path"), must_exist=True)
        files["revision_diagnostics.json"] = _json_bytes(project_revision_handoff(load_json(error_path)))
    return {
        "relative_dir": f"handoffs/{stage}-v{iteration}", "binding": binding,
        "delegation_id": delegation_id, "allowed_artifacts": inputs, "files": files,
    }


def _ordinary_task_text(
    stage: str,
    stage_result: str,
    execution_context: dict[str, Any],
    instructions: str,
) -> str:
    """Round 4.3.3.3.1 correction #2: TASK is never a second authority.

    Every mechanical fact (workspace, delegation_id, request/result directories,
    name patterns, argv) is owned by ``input_manifest.json`` →
    ``execution_context.query_cli`` / ``execution_context.validator_cli``.
    TASK.md only references those contracts and gives human-readable
    guidance; it never restates the authoritative values.
    """
    lines = [
        f"# Stage handoff: {stage}",
        "",
        "This handoff MUST be executed by a fresh independent subagent/child agent. The parent orchestrator must "
        "delegate this exact handoff using the current AI framework's native subagent mechanism and must not perform "
        "this semantic role itself. When you finish, write the Stage Result at ",
        f"`{stage_result}` (see `input_manifest.json` → `result_contract.stage_result_path`). Run every Creator command from any working directory "
        "using the absolute entries declared in `input_manifest.json` under `execution_context`; never substitute "
        "unresolved placeholders. Output paths for artifacts are fixed by `references/output_contract.md`.",
    ]
    query_cli = execution_context.get("query_cli") if isinstance(execution_context, dict) else None
    validator_cli = execution_context.get("validator_cli") if isinstance(execution_context, dict) else None
    if isinstance(query_cli, dict):
        lines.extend([
            "",
            "Training investigation uses the workspace-bound Query CLI. Its single authority is "
            "`input_manifest.json` → `execution_context.query_cli`: the command prefix is its `prefix_argv` "
            "(`--workspace` and `--delegation-id` are already resolved and real); each query request is a file in "
            "`request_directory_absolute` named by `request_name_pattern`; write each result into "
            "`result_directory_absolute` using `result_name_pattern`. A request file may contain one Query v3 object "
            "or one `creator-training-query-batch-v1` bundle, so related investigations can run in one CLI process. "
            "The prefix, for a ready-to-invoke command is:",
            "",
            "    " + " ".join(query_cli["prefix_argv"]),
            "",
        ])
    if isinstance(validator_cli, dict):
        lines.extend([
            "",
            "Validation repair runs through `input_manifest.json` → `execution_context.validator_cli`: the "
            "command prefix is its `prefix_argv`; intermediate attempt reports go to `report_directory_absolute` "
            "named by `report_name_pattern`; the terminating Validator Report is written to "
            "`final_report_absolute`. Ready-to-invoke prefix:",
            "",
            "    " + " ".join(validator_cli["prefix_argv"]),
            "",
        ])
    lines.extend([
        "Use only the Artifact IDs and paths in `input_manifest.json`, plus the explicitly registered source "
        "resources. Do not inspect unrelated workspace files; write requested artifacts into the build workspace "
        f"and finish with the Stage Result at `{stage_result}`. Before returning, run the exact read-only self-check "
        "command in `input_manifest.json` → `result_contract.self_check_argv`; if it fails, repair your own semantic "
        "outputs and rerun it until it passes. Do not ask the parent orchestrator to rewrite semantic artifacts. "
        "Return only the Stage Result path and a short count summary. "
        "Never submit `gate_facts`; they are produced only by the deterministic Stage Validator. The Artifact "
        "Access Policy is a Creator protocol contract, not an operating-system sandbox.",
        "",
        f"{instructions.rstrip()}",
    ])
    return "\n".join(lines) + "\n"


def create_semantic_handoff_exact(root: Path, expected: dict[str, Any]) -> Path:
    """Round 4.3.3.3 §2.1 transactional creation via deterministic sibling staging.

    compute expected handoff (caller)
    → create staging directory
    → exact verify staging
    → atomic rename staging → canonical handoff
    State commit (paused_for_handoff) is done by the caller afterwards.
    """
    root = Path(root).resolve(strict=True)
    relative = expected["relative_dir"]
    target = lexical_workspace_path(root, relative)
    if os.path.lexists(target):
        raise ValueError("semantic handoff path already exists; refusing to reuse or overwrite it")
    parent_relative = target.parent.relative_to(root).as_posix()
    if parent_relative != ".":
        require_directory_chain(root, parent_relative, create=True)
    staging = target.with_name(f"{target.name}.staging-{os.getpid()}")
    if os.path.lexists(staging):
        raise ValueError(f"staging directory already exists: {staging.name}")
    staging.mkdir()
    try:
        for name, payload in expected["files"].items():
            child = staging / name
            child.parent.mkdir(parents=True, exist_ok=True)
            with child.open("xb") as handle:
                handle.write(payload)
        # Exact-verify the staging copy against the deterministic expectation
        # by temporarily pointing the verifier at the staging tree.
        staged_expected = dict(expected)
        staged_expected["relative_dir"] = staging.relative_to(root).as_posix()
        errors = verify_semantic_handoff_exact(root, staged_expected)
        if errors:
            raise ValueError("staged semantic handoff failed exact verification: " + "; ".join(errors))
        os.replace(staging, target)
    except BaseException:
        if os.path.lexists(staging):
            import shutil
            shutil.rmtree(staging, ignore_errors=True)
        raise
    if target.is_symlink() or not target.is_dir():
        raise ValueError("semantic handoff commit did not produce a regular directory")
    return target


def verify_semantic_handoff_exact(root: Path, expected: dict[str, Any]) -> list[str]:
    root = Path(root).resolve(strict=True); errors: list[str] = []
    relative = expected["relative_dir"]
    try:
        target = lexical_workspace_path(root, relative)
        parent_relative = target.parent.relative_to(root).as_posix()
        if parent_relative != ".": require_directory_chain(root, parent_relative, create=False)
        if not os.path.lexists(target) or target.is_symlink() or not target.is_dir():
            raise ValueError("semantic handoff root must be a non-symlink directory")
    except (OSError, ValueError) as exc:
        return [f"semantic handoff root is invalid: {exc}"]
    # Round 4.3.3.3 §3.1 exact tree: recursive file set (nested dirs allowed)
    # with byte equality and symlink-free enforcement.
    expected_names = set(expected["files"])
    actual_files = sorted(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file() and not p.is_symlink())
    if actual_files != sorted(expected_names):
        errors.append(
            f"semantic handoff file set differs from deterministic regeneration: "
            f"expected {sorted(expected_names)}, got {actual_files}"
        )
    # Round 4.3.3.3 §3.1: any directory not implied by a declared file path
    # is an unexpected extra node and must fail closed.
    declared_parents = {str(Path(name).parent).lstrip("/") for name in expected["files"]}
    declared_dirs = {parent for parent in declared_parents if parent and parent != "."}
    declared_dirs.update({"references", "agents", "snapshots"})
    actual_dirs = sorted(set(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_dir() and not p.is_symlink()))
    for directory in actual_dirs:
        if directory not in declared_dirs:
            errors.append(f"semantic handoff contains an unexpected directory entry: {directory}")
    for path in target.rglob("*"):
        if path.is_symlink():
            errors.append(f"semantic handoff entry must not be a symlink: {path.relative_to(target).as_posix()}")
    for name, payload in expected["files"].items():
        path = target / name
        if not os.path.lexists(path) or path.is_symlink() or not path.is_file():
            errors.append(f"semantic handoff required file is not a non-symlink regular file: {name}")
            continue
        try:
            actual = path.read_bytes()
        except OSError as exc:
            errors.append(f"semantic handoff file cannot be read: {name}: {exc}")
            continue
        if actual != payload:
            errors.append(f"semantic handoff file differs from deterministic regeneration: {name}")
    return errors
