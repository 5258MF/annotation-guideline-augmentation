"""Create an automatic, framework-neutral stage handoff.

Inputs are derived from the current State, Stage + Role policy, and Artifact
Registry.  The handoff is a protocol-level boundary, not an operating-system
sandbox.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.annotation_common import atomic_dump_json, load_json, make_report, utc_now
from scripts.artifact_registry import allowed_inputs, allowed_outputs, load_registry
from scripts.audit_reducer import (
    assert_build_wide_invocation_uniqueness,
    collect_known_invocation_ids,
    create_invocation_receipt,
    dossier_slice_for_candidate,
    reduce_audit_packets,
    validate_invocation_receipt,
    verify_packet_collection,
    verify_packet_input,
    write_audit_packet,
)
from scripts.audit_delegation_authority import AuditContext, resolve_audit_context, fanout_regeneration_rows, verify_child_handoff_exact as _shared_verify_child_handoff_exact
from scripts.build_state import ROLE_BY_STAGE, validate_state
from scripts.error_report import project_revision_handoff
from scripts.formal_audit_authority import resolve_current_formal_audit
from scripts.path_integrity import lexical_workspace_path, require_directory_chain
from scripts.semantic_handoff import AGENT_FILES, build_expected_semantic_handoff, create_semantic_handoff_exact, verify_semantic_handoff_exact
from scripts.revision_dossier import revision_slice_for_candidate
from scripts.revision_reducer import apply_revision_delta, reduce_revision_packets
from scripts.validation_sharding import collect_validation_shards, prepare_validation_shards


def _current_inputs(state: dict[str, Any], registry: dict[str, Any], role: str, stage: str | None = None) -> list[dict[str, Any]]:
    stage_name = stage or state.get("current_stage")
    allowed = allowed_inputs(stage_name, role)
    current_ids = set(state.get("artifacts", {}).values())
    inputs = [
        {
            "artifact_id": item["artifact_id"],
            "artifact_type": item["artifact_type"],
            "path": item["path"],
        }
        for item in registry.get("artifacts", [])
        if item.get("artifact_id") in current_ids and item.get("artifact_type") in allowed
    ]
    return sorted(inputs, key=lambda item: item["artifact_id"])


def _registered_resources(workspace: Path, state: dict[str, Any], registry: dict[str, Any], stage: str, role: str) -> list[str]:
    """Never expose registered raw paths to semantic Agents."""
    return []


def _source_paths(workspace: Path, state: dict[str, Any], registry: dict[str, Any]) -> set[str]:
    """Return exact raw source strings for package-level leakage checks."""
    registration_id = state.get("artifacts", {}).get("dataset_registration")
    registration = next(
        (item for item in registry.get("artifacts", []) if item.get("artifact_id") == registration_id),
        None,
    )
    if not registration:
        return set()
    try:
        value = load_json(workspace / registration["path"])
    except (OSError, UnicodeError, json.JSONDecodeError):
        return set()
    paths: set[str] = set()
    partitions = value.get("partitions", {}) if isinstance(value, dict) else {}
    for item in partitions.values() if isinstance(partitions, dict) else []:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            paths.add(item["path"])
    return paths


def validate_handoff_package(
    handoff_dir: Path,
    state: dict[str, Any],
    registry: dict[str, Any],
    allowed_artifacts: list[dict[str, Any]],
    extra_source_resources: list[str] | None = None,
) -> dict[str, Any]:
    """Scan the complete handoff package for forbidden exact IDs and paths."""
    allowed_ids = {item.get("artifact_id") for item in allowed_artifacts}
    forbidden_ids: set[str] = set()
    # Structural stages are allowed to receive the explicitly registered raw
    # resources.  They must not be treated as leaks merely because those same
    # paths are present in the dataset registration.
    allowed_source_paths = set()
    for item in allowed_artifacts:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            allowed_source_paths.add(item["path"].replace("\\", "/"))
    # The caller may include raw resources in a small sidecar list.  Keeping
    # this optional preserves the simple public helper used by tests.
    if extra_source_resources:
        allowed_source_paths.update(str(item).replace("\\", "/") for item in extra_source_resources)
    forbidden_paths: set[str] = _source_paths(handoff_dir.parents[1], state, registry) - allowed_source_paths
    for item in registry.get("artifacts", []):
        if not isinstance(item, dict):
            continue
        artifact_id = item.get("artifact_id")
        path = item.get("path")
        if artifact_id not in allowed_ids and isinstance(artifact_id, str):
            forbidden_ids.add(artifact_id)
        if artifact_id not in allowed_ids and isinstance(path, str):
            forbidden_paths.add(path.replace("\\", "/"))
    errors: list[str] = []
    for path in sorted(handoff_dir.rglob("*")):
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            errors.append(f"cannot scan handoff file {path.name}: {exc}")
            continue
        for artifact_id in sorted(forbidden_ids):
            if artifact_id in content:
                errors.append(f"handoff file {path.name} contains forbidden Artifact ID {artifact_id}")
        normalized = content.replace("\\", "/")
        for source_path in sorted(forbidden_paths):
            if source_path.replace("\\", "/") in normalized:
                errors.append(f"handoff file {path.name} contains forbidden source/artifact path {source_path}")
    return {"valid": not errors, "errors": errors}


def _find_staging(target: Path) -> list[Path]:
    if not target.parent.is_dir():
        return []
    return sorted(
        path for path in target.parent.iterdir()
        if path.name.startswith(target.name + ".staging-")
    )


def _write_fresh_staging(root: Path, expected: dict[str, Any]) -> Path:
    """Clean-path staging writer: creates + verifies staging, deletes it on its
    own partial failure (never on drift found later by the recovery matrix)."""
    target = lexical_workspace_path(root, expected["relative_dir"])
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
        staged_expected = dict(expected)
        staged_expected["relative_dir"] = staging.relative_to(root).as_posix()
        errors = verify_semantic_handoff_exact(root, staged_expected)
        if errors:
            raise ValueError("staged semantic handoff failed exact verification: " + "; ".join(errors))
        return staging
    except BaseException:
        if os.path.lexists(staging):
            import shutil
            shutil.rmtree(staging, ignore_errors=True)
        raise


def _verify_existing_staging(root: Path, expected: dict[str, Any], staging: Path) -> list[str]:
    """Recovery-path staging verification.  NEVER deletes: drift is preserved
    for forensics and fails closed at the matrix boundary."""
    if staging.is_symlink() or not staging.is_dir():
        return [f"leftover staging is not a regular directory: {staging.name}"]
    staged_expected = dict(expected)
    staged_expected["relative_dir"] = staging.relative_to(root).as_posix()
    return verify_semantic_handoff_exact(root, staged_expected)


def _state_commit(root: Path, state: dict[str, Any], relative: str) -> None:
    absolute = (root / relative).resolve()
    try:
        absolute.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(f"handoff path escapes the workspace: {relative}") from exc
    state["status"] = "paused_for_handoff"
    state["handoff"] = relative
    state["stop_reason"] = (
        "fresh specialized subagent required; delegate the exact handoff using the current "
        "framework's native subagent mechanism before advance"
    )
    state["updated_at"] = utc_now()
    atomic_dump_json(root / "build_state.json", state)


def create_handoff(workspace: Path) -> dict[str, Any]:
    """Create/recover one deterministic framework-neutral subagent handoff."""
    root = workspace.resolve()
    state_path = root / "build_state.json"
    state = load_json(state_path)
    report = validate_state(state)
    if not report["valid"]:
        raise ValueError("invalid build state: " + "; ".join(report["errors"]))
    if state["status"] not in {"active", "paused_for_handoff"}:
        raise ValueError("handoff can be created only for an active build")
    stage = state["current_stage"]
    role = state["next_role"]
    if role not in AGENT_FILES:
        raise ValueError("current stage does not require a specialized role")
    registry = load_registry(root)
    expected = build_expected_semantic_handoff(root, state, registry)
    relative = expected["relative_dir"]
    target = root / relative
    inputs = expected["allowed_artifacts"]
    handoff_id = expected["binding"]["handoff_id"]
    delegation_id = expected["delegation_id"]
    package_args = {
        "state": state,
        "registry": registry,
        "allowed_artifacts": inputs,
        "extra_source_resources": _registered_resources(root, state, registry, stage, role),
    }

    def _package_report(candidate: Path) -> dict[str, Any]:
        return validate_handoff_package(candidate, **package_args)

    stagings = _find_staging(target)
    target_exact = not target.is_symlink() and target.is_dir() and not verify_semantic_handoff_exact(root, expected)

    from scripts.subagent_delegation import prepare_delegation_scratch

    def _result(package_report: dict[str, Any]) -> dict[str, Any]:
        prepare_delegation_scratch(root, delegation_id)
        return {
            "handoff": relative,
            "role": role,
            "handoff_id": handoff_id,
            "delegation_id": delegation_id,
            "allowed_artifact_ids": [item["artifact_id"] for item in inputs],
            "package_check": package_report,
        }

    if state["status"] == "paused_for_handoff":
        if stagings:
            raise ValueError("paused build has both a canonical handoff and leftover staging; refusing to guess")
        if not target_exact:
            raise ValueError("paused build has no exact canonical handoff; refusing to continue")
        package_report = _package_report(target)
        if not package_report["valid"]:
            raise ValueError("handoff package failed access check: " + "; ".join(package_report["errors"]))
        return _result(package_report)

    if target_exact:
        package_report = _package_report(target)
        if not package_report["valid"]:
            raise ValueError("handoff package failed access check: " + "; ".join(package_report["errors"]))
        _state_commit(root, state, relative)
        return _result(package_report)

    if len(stagings) == 1:
        staging = stagings[0]
        staging_errors = _verify_existing_staging(root, expected, staging)
        if staging_errors:
            raise ValueError("leftover staging differs from deterministic regeneration; preserved for forensics: " + "; ".join(staging_errors[:3]))
        package_report = _package_report(staging)
        if not package_report["valid"]:
            raise ValueError("leftover staging failed the package access check; preserved for forensics: " + "; ".join(package_report["errors"]))
        staging.replace(target)
        _state_commit(root, state, relative)
        return _result(package_report)
    if len(stagings) > 1:
        raise ValueError(f"multiple leftover staging directories ({[p.name for p in stagings]}); fail closed, preserved for forensics")

    staging = _write_fresh_staging(root, expected)
    try:
        package_report = _package_report(staging)
        if not package_report["valid"]:
            raise ValueError("handoff package failed access check: " + "; ".join(package_report["errors"]))
        staging.replace(target)
    except BaseException:
        if os.path.lexists(staging):
            import shutil
            shutil.rmtree(staging, ignore_errors=True)
        raise
    if target.is_symlink() or not target.is_dir():
        raise ValueError("semantic handoff commit did not produce a regular directory")
    _state_commit(root, state, relative)
    return _result(package_report)


AUDIT_STAGES = {"rule_audit", "revision_audit"}
FANOUT_SCHEMA = "creator-audit-fanout-manifest-v1"


def _registry_entry(registry: dict[str, Any], state: dict[str, Any], kind: str) -> dict[str, Any]:
    artifact_id = state.get("artifacts", {}).get(kind)
    entry = next((item for item in registry.get("artifacts", []) if item.get("artifact_id") == artifact_id), None)
    if not isinstance(entry, dict): raise ValueError(f"registered {kind} is required")
    return entry


def _normalized_training_records(root: Path, registry: dict[str, Any], state: dict[str, Any]) -> list[dict[str, Any]]:
    entry = _registry_entry(registry, state, "normalized_training")
    try:
        rows = [json.loads(line) for line in (root / entry["path"]).read_text(encoding="utf-8").splitlines() if line]
    except (OSError, UnicodeError, json.JSONDecodeError) as exc: raise ValueError(f"normalized Training is invalid JSONL: {exc}") from exc
    if not rows or any(not isinstance(row, dict) for row in rows): raise ValueError("normalized Training must be non-empty JSONL objects")
    return rows


def _fanout_rows(ctx: AuditContext, root: Path, state: dict[str, Any], registry: dict[str, Any]) -> list[dict[str, Any]]:
    """Delegate all fan-out geometry to the acyclic shared authority."""
    return fanout_regeneration_rows(ctx, root, state, registry)


def _expected_child_bytes(root: Path, state: dict[str, Any], registry: dict[str, Any], stage: str, attempt: int, row: dict[str, Any]) -> dict[str, bytes]:
    try:
        from scripts.audit_delegation_authority import expected_child_bytes
    except ImportError:  # pragma: no cover
        from audit_delegation_authority import expected_child_bytes
    return expected_child_bytes(root, state, registry, stage, attempt, row)


def verify_child_handoff_exact(root: Path, state: dict[str, Any], registry: dict[str, Any], ctx: AuditContext, row: dict[str, Any], *, declared_relative: str | None = None) -> list[str]:
    return _shared_verify_child_handoff_exact(root, state, registry, ctx, row, declared_relative=declared_relative)


def _write_child_handoff(root: Path, state: dict[str, Any], registry: dict[str, Any], ctx: AuditContext, row: dict[str, Any]) -> str:
    child = ctx.handoff_base / row["subject_id"]
    expected = _expected_child_bytes(root, state, registry, ctx.stage, ctx.attempt_iteration, row)
    if child.exists():
        for relative in expected:
            path = child / relative
            if path.is_symlink() or not path.is_file(): raise ValueError(f"existing child handoff file missing or symlink: {child.name}/{relative}")
        for relative, payload in expected.items():
            if (child / relative).read_bytes() != payload: raise ValueError(f"existing child handoff differs from deterministic regeneration: {relative}")
    else:
        for relative, payload in expected.items():
            target = child / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
    errors = verify_child_handoff_exact(root, state, registry, ctx, row)
    if errors: raise ValueError("; ".join(errors))
    return child.relative_to(root).as_posix()


def _packet_identity(packet_dir: Path) -> tuple[Any, Any, Any]:
    manifest = load_json(packet_dir / "input" / "input_manifest.json")
    if not isinstance(manifest, dict): raise ValueError("packet input_manifest.json is invalid")
    return manifest.get("packet_id"), manifest.get("subject_type"), manifest.get("subject_id")


def _load_registered(root: Path, state: dict[str, Any], registry: dict[str, Any], kind: str) -> Any:
    artifact_id = state.get("artifacts", {}).get(kind)
    entry = next((item for item in registry.get("artifacts", []) if item.get("artifact_id") == artifact_id), None)
    if not isinstance(entry, dict): raise ValueError(f"registered {kind} is required")
    try: return load_json(root / entry["path"])
    except (OSError, UnicodeError, json.JSONDecodeError) as exc: raise ValueError(f"registered {kind} is invalid JSON: {exc}") from exc


def _training_sample_ids(root: Path, state: dict[str, Any], registry: dict[str, Any]) -> list[str]:
    artifact_id = state.get("artifacts", {}).get("normalized_training")
    entry = next((item for item in registry.get("artifacts", []) if item.get("artifact_id") == artifact_id), None)
    if not isinstance(entry, dict): raise ValueError("registered normalized_training is required")
    try:
        rows = [json.loads(line) for line in (root / entry["path"]).read_text(encoding="utf-8").splitlines() if line]
    except (OSError, UnicodeError, json.JSONDecodeError) as exc: raise ValueError(f"normalized Training is invalid JSONL: {exc}") from exc
    if not rows or any(not isinstance(row, dict) or not isinstance(row.get("sample_id"), str) for row in rows):
        raise ValueError("normalized Training must be non-empty JSONL objects with sample_id")
    return [row["sample_id"] for row in rows]


def _audit_subjects(root: Path, state: dict[str, Any], registry: dict[str, Any], stage: str) -> tuple[list[tuple[str, str, Any, Any]], list[str]]:
    """Return only (subjects, sample_ids); iteration ownership belongs to AuditContext."""
    sample_ids = _training_sample_ids(root, state, registry)
    if stage == "rule_audit":
        dossier = _load_registered(root, state, registry, "induction_dossier"); candidates = _load_registered(root, state, registry, "rule_candidates")
        subjects = [(rule["rule_id"], "initial_rule", rule, dossier_slice_for_candidate(dossier, rule)) for rule in candidates.get("rules", [])]
        return subjects, sample_ids
    try: previous, _, _ = resolve_current_formal_audit(root, state=state, registry=registry)
    except ValueError as exc: raise ValueError(f"revision_audit requires current Formal Audit authority: {exc}") from exc
    dossier = _load_registered(root, state, registry, "revision_dossier"); candidates = _load_registered(root, state, registry, "revision_candidates")
    projection = project_revision_handoff(_load_registered(root, state, registry, "error_report"))
    previous_rules = {rule["rule_id"]: rule for rule in previous.get("rules", [])}
    subjects = []
    for item in candidates.get("candidates", []):
        subject = previous_rules.get(item.get("source_rule_id")) if item.get("action") == "retire" else item.get("candidate")
        subjects.append((item.get("revision_id"), f"revision_{item.get('action')}", subject, revision_slice_for_candidate(projection, dossier, item)))
    return subjects, sample_ids


def prepare_audit_packets(workspace: Path, *, stage: str | None = None) -> dict[str, Any]:
    """Deterministically create packets, child handoffs and the fan-out manifest; no receipts."""
    root = workspace.resolve(); state_path = root / "build_state.json"; state = load_json(state_path)
    report = validate_state(state)
    if not report["valid"]: raise ValueError("invalid build state: " + "; ".join(report["errors"]))
    if state["status"] not in {"active", "paused_for_handoff"}: raise ValueError("audits can be prepared only for an active build")
    stage_name = stage or state.get("current_stage")
    if stage_name not in AUDIT_STAGES: raise ValueError("--stage must be rule_audit or revision_audit")
    registry = load_registry(root)
    ctx = resolve_audit_context(root, state, stage_name)
    rows = _fanout_rows(ctx, root, state, registry)
    created: list[str] = []; skipped: list[str] = []; children: list[str] = []
    manifest_rows: list[dict[str, Any]] = []
    for row in rows:
        relative = row["shard_relative_path"]; packet_dir = row["packet_dir"]
        if packet_dir.exists():
            errors = verify_packet_input(packet_dir, candidate=row["candidate"], dossier_slice=row["slice_value"], training_sample_ids=row["sample_ids"], iteration=ctx.attempt_iteration, subject_type=row["subject_type"], subject_id=row["subject_id"])
            if errors: raise ValueError(f"existing audit packet differs from deterministic regeneration ({relative}): " + "; ".join(errors))
            skipped.append(relative)
        else:
            write_audit_packet(packet_dir, candidate=row["candidate"], dossier_slice=row["slice_value"], training_sample_ids=row["sample_ids"], iteration=ctx.attempt_iteration, subject_type=row["subject_type"], subject_id=row["subject_id"])
            created.append(relative)
        packet_id, _, _ = _packet_identity(packet_dir)
        child_relative = _write_child_handoff(root, state, registry, ctx, row)
        from scripts.subagent_delegation import audit_delegation_id, prepare_delegation_scratch
        delegation_id = audit_delegation_id(stage_name, ctx.attempt_iteration, row["subject_id"])
        prepare_delegation_scratch(root, delegation_id)
        children.append(child_relative)
        manifest_rows.append({"subject_id": row["subject_id"], "subject_type": row["subject_type"], "packet_id": packet_id, "shard_relative_path": relative, "child_handoff_relative_path": child_relative})
    manifest_rows.sort(key=lambda item: item["subject_id"])
    fanout_value = {"schema_version": FANOUT_SCHEMA, "stage": stage_name, "base_iteration": ctx.base_iteration, "attempt_iteration": ctx.attempt_iteration, "subjects": manifest_rows}
    manifest_path = ctx.fanout_manifest_path
    if manifest_path.exists():
        if load_json(manifest_path) != fanout_value: raise ValueError("existing fanout_manifest.json differs from deterministic regeneration")
    else:
        atomic_dump_json(manifest_path, fanout_value)
    return {"stage": stage_name, "base_iteration": ctx.base_iteration, "attempt_iteration": ctx.attempt_iteration, "created": created, "skipped": skipped, "receipts_created": 0, "fanout_manifest": manifest_path.relative_to(root).as_posix(), "child_handoffs": sorted(children), "subjects": [item["subject_id"] for item in manifest_rows]}


def _load_fanout_manifest(root: Path, state: dict[str, Any], stage: str) -> tuple[AuditContext, list[dict[str, Any]]]:
    """Load the manifest through the shared acyclic Audit authority."""
    try:
        from scripts.audit_delegation_authority import load_and_validate_fanout, resolve_audit_context
        from scripts.artifact_registry import load_registry
    except ImportError:  # pragma: no cover
        from audit_delegation_authority import load_and_validate_fanout, resolve_audit_context
        from artifact_registry import load_registry
    ctx = resolve_audit_context(root, state, stage)
    registry = load_registry(root)
    return load_and_validate_fanout(root, state, registry, ctx)


def _tree_symlinks(target: Path) -> list[str]:
    found: list[str] = []
    if target.is_symlink(): return [target.name]
    for path in target.rglob("*"):
        if path.is_symlink(): found.append(path.relative_to(target).as_posix())
    return found


def authorize_audit_invocation(workspace: Path, packet: str | None) -> dict[str, Any]:
    """Authorize one audit-subagent delegation and mint its Creator receipt."""
    if not packet: raise ValueError("authorize-audit requires --packet")
    root = workspace.resolve()
    state = load_json(root / "build_state.json"); report = validate_state(state)
    if not report["valid"]: raise ValueError("invalid build state: " + "; ".join(report["errors"]))
    if state["status"] not in {"active", "paused_for_handoff"}: raise ValueError("authorize-audit requires an active build")
    stage_name = state.get("current_stage")
    if stage_name not in AUDIT_STAGES: raise ValueError("authorize-audit is only legal while current_stage is rule_audit or revision_audit")
    registry = load_registry(root)
    ctx, manifest_subjects = _load_fanout_manifest(root, state, stage_name)
    shard_map = {item["shard_relative_path"]: item for item in manifest_subjects}
    normalized_packet = packet.replace("\\", "/").rstrip("/")
    target = (root / normalized_packet).resolve()
    try: target.relative_to(root)
    except ValueError as exc: raise ValueError("audit packet must live inside the build workspace") from exc
    row = shard_map.get(normalized_packet)
    if row is None: raise ValueError("authorization refused: the packet is not a subject of the current fan-out manifest")
    if not (target / "input").is_dir(): raise ValueError("audit packet directory not found")
    rows = _fanout_rows(ctx, root, state, registry)
    regen = next((item for item in rows if item["subject_id"] == row.get("subject_id")), None)
    if regen is None: raise ValueError("authorization refused: manifest subject is not derivable from State+Registry")
    if row.get("subject_type") != regen["subject_type"] or row.get("subject_id") != regen["subject_id"]:
        raise ValueError("authorization refused: manifest subject identity mismatch")
    packet_id, subject_type, subject_id = _packet_identity(target)
    if packet_id != row.get("packet_id") or subject_type != row.get("subject_type") or subject_id != row.get("subject_id"):
        raise ValueError("authorization refused: packet identity does not match the manifest entry")
    errors = verify_packet_input(target, candidate=regen["candidate"], dossier_slice=regen["slice_value"], training_sample_ids=regen["sample_ids"], iteration=ctx.attempt_iteration, subject_type=regen["subject_type"], subject_id=regen["subject_id"])
    if errors: raise ValueError("deterministic packet regeneration failed: " + "; ".join(errors))
    if (target / "execution" / "auditor_invocation.json").exists():
        raise ValueError("auditor invocation receipt already exists; duplicate delegation is forbidden")
    for sub in ("execution", "output"):
        directory = target / sub
        if directory.is_symlink() or not directory.is_dir() or any(directory.iterdir()):
            raise ValueError(f"packet {sub}/ must exist and be empty before delegation authorization")
    symlinks = _tree_symlinks(target)
    if symlinks: raise ValueError(f"audit packet contains symlink nodes: {symlinks[:3]}")
    child_errors = verify_child_handoff_exact(root, state, registry, ctx, regen, declared_relative=row.get("child_handoff_relative_path"))
    if child_errors: raise ValueError("; ".join(child_errors))
    known = collect_known_invocation_ids(root, registry)
    # Current invocation identity authority = fan-out manifest subjects ONLY.
    # Non-manifest directories under the packet base are ignored here entirely:
    # their receipts never enter the identity set and can never block a legal
    # delegation. Structural pollution of the fan-out is still fail-closed at
    # collect time and at both Audit Gates.
    seen_current: dict[str, str] = {}
    for shard_relative, _manifest_row in shard_map.items():
        shard_dir = root / shard_relative
        receipt_path = shard_dir / "execution" / "auditor_invocation.json"
        if not receipt_path.exists():
            continue
        try:
            value = json.loads(receipt_path.read_text(encoding="utf-8"))
            packet_manifest = load_json(shard_dir / "input" / "input_manifest.json")
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError(f"active fan-out receipt or packet manifest is unreadable ({receipt_path}): {exc}") from exc
        if not isinstance(packet_manifest, dict):
            raise ValueError(f"active fan-out packet input_manifest.json is invalid: {shard_relative}")
        errors = validate_invocation_receipt(value, packet_manifest)
        if errors:
            raise ValueError(f"active fan-out receipt is invalid ({receipt_path}): " + "; ".join(errors))
        invocation = value["invocation_id"]
        if invocation in seen_current:
            raise ValueError(f"duplicate invocation id inside the current fan-out manifest shards ({seen_current[invocation]}): {invocation}")
        seen_current[invocation] = shard_relative
        known.add(invocation)
    receipt = create_invocation_receipt(target)
    if receipt["invocation_id"] in known:
        (target / "execution" / "auditor_invocation.json").unlink(missing_ok=True)
        raise ValueError("generated invocation id collides with registered history; receipt rolled back")
    from scripts.subagent_delegation import audit_delegation_id, prepare_delegation_scratch
    delegation_id = audit_delegation_id(stage_name, ctx.attempt_iteration, row["subject_id"])
    prepare_delegation_scratch(root, delegation_id)
    return {"packet": target.relative_to(root).as_posix(), "delegation_id": delegation_id, **receipt}


def collect_audit_outputs(workspace: Path, *, stage: str | None = None) -> dict[str, Any]:
    """Full closure over manifest shards: validation chain + canonical reducer outputs."""
    root = workspace.resolve(); state = load_json(root / "build_state.json")
    report = validate_state(state)
    if not report["valid"]: raise ValueError("invalid build state: " + "; ".join(report["errors"]))
    stage_name = stage or state.get("current_stage")
    if stage_name not in AUDIT_STAGES: raise ValueError("--stage must be rule_audit or revision_audit")
    registry = load_registry(root)
    ctx, manifest_subjects = _load_fanout_manifest(root, state, stage_name)
    shard_map = {item["shard_relative_path"]: item for item in manifest_subjects}
    rows = _fanout_rows(ctx, root, state, registry)
    actual_dirs = sorted(path.name for path in ctx.packet_base.iterdir() if path.is_dir()) if ctx.packet_base.is_dir() else []
    manifest_dirs = sorted(row["shard_relative_path"].rsplit("/", 1)[-1] for row in manifest_subjects)
    failures: list[str] = []
    if actual_dirs != manifest_dirs: failures.append("shard directory set does not match the fan-out manifest")
    results: dict[str, list[str]] = {}
    for row in rows:
        shard = shard_map.get(row["shard_relative_path"])
        if shard is None: failures.append(f"manifest is missing subject {row['subject_id']}"); continue
        errors = verify_packet_collection(row["packet_dir"])
        errors.extend(verify_packet_input(row["packet_dir"], candidate=row["candidate"], dossier_slice=row["slice_value"], training_sample_ids=row["sample_ids"], iteration=ctx.attempt_iteration, subject_type=row["subject_type"], subject_id=row["subject_id"]))
        packet_id, subject_type, subject_id = _packet_identity(row["packet_dir"])
        if packet_id != shard.get("packet_id") or subject_type != shard.get("subject_type") or subject_id != shard.get("subject_id"):
            errors.append("packet identity does not match the manifest entry")
        symlinks = _tree_symlinks(row["packet_dir"])
        if symlinks: errors.append(f"contains symlink nodes: {symlinks[:3]}")
        child_errors = verify_child_handoff_exact(root, state, registry, ctx, row, declared_relative=shard.get("child_handoff_relative_path"))
        errors.extend(child_errors)
        results[row["subject_id"]] = errors
        failures.extend(errors)
    packets = [row["packet_dir"] for row in rows]
    uniqueness = assert_build_wide_invocation_uniqueness(packets, collect_known_invocation_ids(root, registry)) if not failures else ["skipped: earlier validation failures"]
    failures.extend(uniqueness)
    if failures:
        return {
            **make_report(failures, []), "stage": stage_name, "iteration": ctx.attempt_iteration,
            "packets": {name: errors for name, errors in results.items()}, "uniqueness_errors": uniqueness,
            "formal_artifacts": [], "next_stage": None, "stage_result": None,
        }
    formal_artifacts: list[dict[str, str]] = []; next_stage: str | None = None
    try:
        records = _normalized_training_records(root, registry, state)
        contract = _load_registered(root, state, registry, "dataset_task_contract")
        formal_dir = root / "diagnostics" / "formal"
        formal_dir.mkdir(parents=True, exist_ok=True)
        if stage_name == "rule_audit":
            canonical = reduce_audit_packets(packets, records, contract, iteration=ctx.base_iteration)
            relative_path = f"diagnostics/formal/rule_audit_v{ctx.base_iteration}.json"
            atomic_dump_json(root / relative_path, canonical)
            formal_artifacts.append({"kind": "rule_audit", "path": relative_path})
            next_stage = "skill_assembly"
        else:
            try: previous, _, _ = resolve_current_formal_audit(root, state=state, registry=registry)
            except ValueError as exc: raise ValueError(f"revision collect requires current Formal Audit authority: {exc}") from exc
            candidates_value = _load_registered(root, state, registry, "revision_candidates")
            expected_revision = reduce_revision_packets({row["subject_id"]: row["packet_dir"] for row in rows}, records, contract, previous, candidates_value, iteration=ctx.attempt_iteration)
            revised = apply_revision_delta(previous, expected_revision)
            admitted_count = sum(1 for item in expected_revision.get("revisions", []) if isinstance(item, dict) and item.get("admitted") is True)
            revision_relative = f"diagnostics/formal/revision_audit_v{ctx.attempt_iteration}.json"
            atomic_dump_json(root / revision_relative, expected_revision)
            formal_artifacts.append({"kind": "revision_audit", "path": revision_relative})
            if admitted_count:
                revised_relative = f"diagnostics/formal/revised_rule_audit_v{ctx.attempt_iteration}.json"
                atomic_dump_json(root / revised_relative, revised)
                formal_artifacts.append({"kind": "revised_rule_audit", "path": revised_relative})
                next_stage = "skill_assembly"
            else:
                next_stage = "finalize"
        result_draft = {
            "schema_version": "creator-stage-result-v1",
            "stage": stage_name,
            "role": ROLE_BY_STAGE[stage_name],
            "status": "completed",
            "checks": [],
            "unresolved_questions": [],
            "artifacts": [{"kind": item["kind"], "path": item["path"]} for item in formal_artifacts],
            "next_stage": next_stage,
        }
        result_relative = f"results/{stage_name}-v{ctx.attempt_iteration}-result.json"
        (root / "results").mkdir(parents=True, exist_ok=True)
        atomic_dump_json(root / result_relative, result_draft)
    except ValueError as exc:
        failures.append(f"canonical reduction failed: {exc}")
    valid = not failures
    return {
        **make_report([] if valid else failures, []),
        "stage": stage_name,
        "iteration": ctx.attempt_iteration,
        "packets": {name: errors for name, errors in results.items()},
        "uniqueness_errors": uniqueness,
        "formal_artifacts": formal_artifacts,
        "next_stage": next_stage,
        "stage_result": f"results/{stage_name}-v{ctx.attempt_iteration}-result.json" if next_stage else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage handoff and framework-neutral semantic delegation lifecycle")
    parser.add_argument("workspace", type=Path)
    parser.add_argument("phase", nargs="?", default=None, choices=["prepare-audits", "authorize-audit", "collect-audits", "prepare-validation-shards", "collect-validation-shards"])
    parser.add_argument("--stage", choices=["rule_audit", "revision_audit"])
    parser.add_argument("--packet")
    parser.add_argument("--shard-size", type=int, default=30)
    args = parser.parse_args()
    from scripts.annotation_common import configure_utf8_stdio
    configure_utf8_stdio()
    try:
        if args.phase == "prepare-audits":
            if not args.stage: parser.error("prepare-audits requires --stage rule_audit|revision_audit")
            result = prepare_audit_packets(args.workspace, stage=args.stage)
        elif args.phase == "authorize-audit": result = authorize_audit_invocation(args.workspace, args.packet)
        elif args.phase == "collect-audits":
            if not args.stage: parser.error("collect-audits requires --stage rule_audit|revision_audit")
            result = collect_audit_outputs(args.workspace, stage=args.stage)
        elif args.phase == "prepare-validation-shards": result = prepare_validation_shards(args.workspace, shard_size=args.shard_size)
        elif args.phase == "collect-validation-shards": result = collect_validation_shards(args.workspace)
        else: result = create_handoff(args.workspace)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        parser.exit(1, f"{args.phase or 'handoff creation'} failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
