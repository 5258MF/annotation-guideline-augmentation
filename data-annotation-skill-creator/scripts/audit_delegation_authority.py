"""Shared, acyclic Audit delegation authority.

Dependency direction (frozen):

    audit protocol / Registry / State / dossier authorities
                        |
         audit_delegation_authority  (this module)
           /                          \\
create_stage_handoff                 stage validators

This module MUST NOT import create_stage_handoff or stage_validators. It is the
ONLY implementation of:

    AuditContext / attempt geometry
    fan-out regeneration + exact fan-out validation
    child handoff expected-bytes + exact-tree verification
    packet input verification binding
    invocation-receipt validation for authorization/admission/historical replay

Two phases are deliberately distinct:

    build_expected_audit_subject(...)      prepare phase -- no receipt required
    resolve_audit_subject_authority(...)   authorized phase -- receipt REQUIRED
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from .annotation_common import load_json
    from .audit_reducer import (
        dossier_slice_for_candidate,
        validate_invocation_receipt,
        verify_packet_input,
    )
    from .revision_dossier import revision_slice_for_candidate
    from .error_report import project_revision_handoff
    from .formal_audit_authority import resolve_current_formal_audit
except ImportError:  # pragma: no cover - direct-script execution
    from annotation_common import load_json
    from audit_reducer import (
        dossier_slice_for_candidate,
        validate_invocation_receipt,
        verify_packet_input,
    )
    from revision_dossier import revision_slice_for_candidate
    from error_report import project_revision_handoff
    from formal_audit_authority import resolve_current_formal_audit


AUDIT_STAGES = {"rule_audit", "revision_audit"}
FANOUT_SCHEMA = "creator-audit-fanout-manifest-v1"
QUERY_ACCESS_SCHEMA = "creator-audit-query-access-v3"
CHILD_FILES = ("TASK.md", "snapshots/dataset_task_contract.json", "snapshots/mechanical_manifest.json", "snapshots/query_access.json", "agents/rule-auditor.md")


@dataclass(frozen=True)
class AuditContext:
    stage: str
    base_iteration: int
    attempt_iteration: int
    packet_base: Path
    fanout_manifest_path: Path
    handoff_base: Path


def resolve_audit_context(workspace: Path, state: dict[str, Any], stage: str) -> AuditContext:
    """Single authority for audit attempt geometry; callers never recompute iterations."""
    if stage not in AUDIT_STAGES: raise ValueError("stage must be rule_audit or revision_audit")
    base = state["iteration"]["current"]
    attempt = base + (1 if stage == "revision_audit" else 0)
    packet_base = Path(workspace) / "diagnostics" / "audits" / f"v{attempt}"
    return AuditContext(
        stage=stage,
        base_iteration=base,
        attempt_iteration=attempt,
        packet_base=packet_base,
        fanout_manifest_path=packet_base / "fanout_manifest.json",
        handoff_base=Path(workspace) / "handoffs" / f"{stage}-v{attempt}",
    )


def _registry_entry(registry: dict[str, Any], state: dict[str, Any], kind: str) -> dict[str, Any]:
    artifact_id = state.get("artifacts", {}).get(kind)
    entry = next((item for item in registry.get("artifacts", []) if item.get("artifact_id") == artifact_id), None)
    if not isinstance(entry, dict): raise ValueError(f"registered {kind} is required")
    return entry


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


def fanout_regeneration_rows(context: AuditContext, root: Path, state: dict[str, Any], registry: dict[str, Any]) -> list[dict[str, Any]]:
    """Recompute the exact legal shard set from State+Registry; callers never glob."""
    subjects, sample_ids = _audit_subjects(root, state, registry, context.stage)
    rows = []
    for subject_id, subject_type, candidate, slice_value in subjects:
        sid = str(subject_id)
        rows.append({
            "subject_id": sid,
            "subject_type": subject_type,
            "candidate": candidate,
            "slice_value": slice_value,
            "packet_dir": context.packet_base / sid,
            "shard_relative_path": f"diagnostics/audits/v{context.attempt_iteration}/{sid}",
            "child_handoff_relative_path": f"handoffs/{context.stage}-v{context.attempt_iteration}/{sid}",
            "sample_ids": sample_ids,
        })
    return rows


def _build_label(state: dict[str, Any], registry: dict[str, Any]) -> str:
    training_id = _registry_entry(registry, state, "normalized_training")["artifact_id"]
    return f"{state['build_id']}:{training_id}"


def _query_access_document(root: Path, stage: str, attempt: int, row: dict[str, Any]) -> dict[str, Any]:
    """Round 4.3.3.3.1 §6-2: the ONLY machine-readable Query access contract an
    Auditor child may use. It binds the specific subject delegation id and the
    deterministic scratch request/result directories; ``TASK.md`` only
    references it and is never a second Query authority."""
    from .subagent_delegation import audit_delegation_id, delegation_scratch
    from .semantic_stage_contract import build_multi_query_contract, validate_query_cli_contract

    delegation_id = audit_delegation_id(stage, attempt, row["subject_id"])
    script = Path(__file__).resolve().parents[1] / "scripts" / "query_protocol.py"
    query_cli = build_multi_query_contract(
        python=str(Path(sys.executable)),
        query_protocol_absolute=str(script),
        workspace_absolute=str(Path(root)),
        delegation_id_actual=delegation_id,
        scratch_directory_absolute=str(delegation_scratch(root, delegation_id)),
    )
    cli_errors = validate_query_cli_contract(query_cli)
    if cli_errors:
        raise ValueError("audit query_cli failed exact validation: " + "; ".join(cli_errors))
    return {
        "schema_version": QUERY_ACCESS_SCHEMA,
        "stage": stage,
        "attempt_iteration": attempt,
        "subject_id": row["subject_id"],
        "subject_type": row["subject_type"],
        "packet_relative_path": row["shard_relative_path"],
        "delegation_id": delegation_id,
        "query_cli": dict(query_cli),
        "self_check_argv": [
            str(Path(sys.executable)),
            "-B",
            str(Path(__file__).resolve().parents[1] / "scripts" / "validate_audit_output.py"),
            "--workspace",
            str(Path(root)),
            "--packet",
            str(Path(root) / row["shard_relative_path"]),
        ],
    }


def _child_task_text(state: dict[str, Any], stage: str, attempt: int, row: dict[str, Any], build_label: str) -> str:
    from .subagent_delegation import audit_delegation_id

    delegation_id = audit_delegation_id(stage, attempt, row["subject_id"])
    return (
        f"# Auditor child handoff: {stage}\n\n"
        f"- build_id: {build_label}\n"
        f"- stage: {stage}\n"
        f"- attempt_iteration: {attempt}\n"
        f"- subject_type: {row['subject_type']}\n"
        f"- subject_id: {row['subject_id']}\n"
        f"- delegation id: {delegation_id}\n"
        f"- packet: {row['shard_relative_path']}\n\n"
        "Work only inside this child handoff directory and the packet it names.\n"
        "Training investigation uses the workspace-bound Query v3 CLI. Its single authority is the "
        "machine-readable `snapshots/query_access.json` in this handoff: it binds the real delegation id and "
        "carries the exact request/result scratch directories and name patterns. The command prefix is "
        "`query_cli.prefix_argv`; request files are created with `query_cli.request_name_pattern` under "
        "`query_cli.request_directory_absolute`; results are written with `query_cli.result_name_pattern` "
        "under `query_cli.result_directory_absolute`. Never substitute placeholders or invent paths.\n\n"
        "After writing both packet outputs, run the exact read-only `self_check_argv` from "
        "`snapshots/query_access.json`. If validation fails, repair your own Auditor outputs and rerun it until it "
        "passes. The parent orchestrator must not rewrite your verdict, scope or observations.\n\n"
        "Write exactly two output files into the packet:\n"
        f"- {row['shard_relative_path']}/output/semantic_verdict.json\n"
        f"- {row['shard_relative_path']}/output/sample_decisions.jsonl\n\n"
        "Do not inspect unrelated workspace files. The parent orchestrator MUST delegate this exact handoff to a fresh "
        "independent rule_auditor subagent using the current AI framework's native subagent mechanism. The parent must not "
        "perform this audit itself.\n"
    )


def expected_child_bytes(root: Path, state: dict[str, Any], registry: dict[str, Any], stage: str, attempt: int, row: dict[str, Any]) -> dict[str, bytes]:
    contract_entry = _registry_entry(registry, state, "dataset_task_contract"); manifest_entry = _registry_entry(registry, state, "mechanical_manifest")
    canonical_agents = Path(__file__).resolve().parents[1] / "agents" / "rule-auditor.md"
    query_access = _query_access_document(root, stage, attempt, row)
    return {
        "TASK.md": _child_task_text(state, stage, attempt, row, _build_label(state, registry)).encode("utf-8"),
        "snapshots/dataset_task_contract.json": (root / contract_entry["path"]).read_bytes(),
        "snapshots/mechanical_manifest.json": (root / manifest_entry["path"]).read_bytes(),
        "snapshots/query_access.json": (json.dumps(query_access, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        "agents/rule-auditor.md": canonical_agents.read_bytes(),
    }


# Backwards-compatible internal alias used across the sunk implementation.
_expected_child_bytes = expected_child_bytes


def tree_symlinks(target: Path) -> list[str]:
    found: list[str] = []
    if target.is_symlink(): return [target.name]
    for path in target.rglob("*"):
        if path.is_symlink(): found.append(path.relative_to(target).as_posix())
    return found


def verify_child_handoff_exact(root: Path, state: dict[str, Any], registry: dict[str, Any], ctx: AuditContext, row: dict[str, Any], *, declared_relative: str | None = None) -> list[str]:
    """Exact child handoff boundary check: recursive file/dir set + bytes + symlinks."""
    derived_relative = f"handoffs/{ctx.stage}-v{ctx.attempt_iteration}/{row['subject_id']}"
    if declared_relative is not None and declared_relative != derived_relative:
        return [f"child handoff declared path {declared_relative!r} does not match the AuditContext authority {derived_relative!r}"]
    child = ctx.handoff_base / str(row["subject_id"])
    errors: list[str] = []
    prefix = f"child handoff {ctx.stage}-v{ctx.attempt_iteration}/{row['subject_id']}"
    if child.is_symlink() or not child.is_dir():
        return [f"{prefix}: directory is missing"]
    expected_dirs = ["agents", "snapshots"]
    actual_files = sorted(p.relative_to(child).as_posix() for p in child.rglob("*") if p.is_file() and not p.is_symlink())
    actual_dirs = sorted(set(p.relative_to(child).as_posix() for p in child.rglob("*") if p.is_dir() and not p.is_symlink()))
    if actual_files != sorted(CHILD_FILES) or actual_dirs != expected_dirs:
        errors.append(f"{prefix}: file/directory set is not exact (files={actual_files}, dirs={actual_dirs})")
        return errors
    symlinks = tree_symlinks(child)
    if symlinks: errors.append(f"{prefix}: contains symlink nodes: {symlinks[:3]}"); return errors
    expected = expected_child_bytes(root, state, registry, ctx.stage, ctx.attempt_iteration, row)
    actual = {relative: (child / relative).read_bytes() for relative in CHILD_FILES}
    if actual != expected: errors.append(f"{prefix}: differs from deterministic regeneration")
    return errors


def packet_identity(packet_dir: Path) -> tuple[Any, Any, Any]:
    manifest = load_json(packet_dir / "input" / "input_manifest.json")
    if not isinstance(manifest, dict): raise ValueError("packet input_manifest.json is invalid")
    return manifest.get("packet_id"), manifest.get("subject_type"), manifest.get("subject_id")


# ---------------------------------------------------------------------------
# Frozen path authority (Round 4.3.3.3 §1)
# ---------------------------------------------------------------------------

def packet_relative_path(ctx: AuditContext, subject_id: str) -> str:
    return f"diagnostics/audits/v{ctx.attempt_iteration}/{subject_id}"


def child_handoff_relative_path(ctx: AuditContext, subject_id: str) -> str:
    return f"handoffs/{ctx.stage}-v{ctx.attempt_iteration}/{subject_id}"


# ---------------------------------------------------------------------------
# Public API (plan §1)
# ---------------------------------------------------------------------------

def build_expected_fanout(
    workspace: Path,
    state: dict[str, Any],
    registry: dict[str, Any],
    context: AuditContext,
) -> dict[str, Any]:
    """Prepare-phase authority: deterministic fan-out expectation.

    Requires NO invocation receipts.  Returns the exact legal manifest value
    (packet identities included) plus regeneration rows for packet writing.
    """
    root = Path(workspace)
    rows = fanout_regeneration_rows(context, root, state, registry)
    manifest_rows = []
    for row in rows:
        if not (row["packet_dir"] / "input" / "input_manifest.json").is_file():
            raise ValueError(f"packet is not prepared yet: {row['shard_relative_path']}")
        packet_id, _, _ = packet_identity(row["packet_dir"])
        manifest_rows.append({
            "subject_id": row["subject_id"],
            "subject_type": row["subject_type"],
            "packet_id": packet_id,
            "shard_relative_path": row["shard_relative_path"],
            "child_handoff_relative_path": row["child_handoff_relative_path"],
        })
    manifest_rows.sort(key=lambda item: item["subject_id"])
    return {
        "schema_version": FANOUT_SCHEMA,
        "stage": context.stage,
        "base_iteration": context.base_iteration,
        "attempt_iteration": context.attempt_iteration,
        "subjects": manifest_rows,
    }, rows


def load_and_validate_fanout(
    workspace: Path,
    state: dict[str, Any],
    registry: dict[str, Any],
    context: AuditContext,
) -> tuple[AuditContext, list[dict[str, Any]]]:
    """Load the on-disk fanout manifest under the single AuditContext and
    validate shape, geometry and path authority exactly (receipt-agnostic).
    """
    del state, registry
    root = Path(workspace)
    manifest_path = context.fanout_manifest_path
    if not manifest_path.is_file(): raise ValueError("prepare-audits must run before authorize-audit/collect-audits: fanout_manifest.json is missing")
    value = load_json(manifest_path)
    expected_shape = {"schema_version", "stage", "base_iteration", "attempt_iteration", "subjects"}
    row_fields = {"subject_id", "subject_type", "packet_id", "shard_relative_path", "child_handoff_relative_path"}
    if not isinstance(value, dict) or set(value) != expected_shape or value.get("schema_version") != FANOUT_SCHEMA:
        raise ValueError("fanout_manifest.json has an invalid shape")
    if value.get("stage") != context.stage or value.get("base_iteration") != context.base_iteration or value.get("attempt_iteration") != context.attempt_iteration:
        raise ValueError("fanout_manifest.json does not match the current State authority")
    subjects = value.get("subjects")
    if not isinstance(subjects, list) or any(not isinstance(item, dict) or set(item) != row_fields for item in subjects):
        raise ValueError("fanout_manifest.json subject rows must have the exact five-field shape")
    identifiers = [item["subject_id"] for item in subjects]
    shards = [item["shard_relative_path"] for item in subjects]
    packets = [item["packet_id"] for item in subjects]
    if len(set(identifiers)) != len(identifiers): raise ValueError("fanout_manifest.json contains duplicate subject IDs")
    if len(set(shards)) != len(shards): raise ValueError("fanout_manifest.json contains duplicate shard paths")
    if len(set(packets)) != len(packets): raise ValueError("fanout_manifest.json contains duplicate packet IDs")
    if identifiers != sorted(identifiers): raise ValueError("fanout_manifest.json subjects must be sorted by subject ID")
    for item in subjects:
        if item["shard_relative_path"] != packet_relative_path(context, item["subject_id"]) or item["child_handoff_relative_path"] != child_handoff_relative_path(context, item["subject_id"]):
            raise ValueError("fanout_manifest.json shard/child paths do not match the AuditContext authority")
    return context, subjects


def build_expected_audit_subject(
    workspace: Path,
    state: dict[str, Any],
    registry: dict[str, Any],
    context: AuditContext,
    manifest_subject: dict[str, Any],
) -> dict[str, Any]:
    """Internal prepare-phase expectation for ONE manifest subject.

    No receipt is required or inspected.  Verifies the packet input bytes
    regenerate exactly and that the child handoff tree matches the declared
    authority; returns every frozen path fact about the subject.
    """
    root = Path(workspace)
    rows = fanout_regeneration_rows(context, root, state, registry)
    regen = next((row for row in rows if row["subject_id"] == manifest_subject.get("subject_id")), None)
    if regen is None:
        raise ValueError("manifest subject is not derivable from State+Registry")
    shard = manifest_subject.get("shard_relative_path")
    if shard != regen["shard_relative_path"]:
        raise ValueError("manifest shard path does not match the AuditContext authority")
    if manifest_subject.get("child_handoff_relative_path") != regen["child_handoff_relative_path"]:
        raise ValueError("manifest child handoff path does not match the AuditContext authority")
    packet_dir = root / regen["shard_relative_path"]
    if packet_dir.is_symlink() or not packet_dir.is_dir():
        raise ValueError(f"audit packet directory not found: {regen['shard_relative_path']}")
    errors = verify_packet_input(packet_dir, candidate=regen["candidate"], dossier_slice=regen["slice_value"], training_sample_ids=regen["sample_ids"], iteration=context.attempt_iteration, subject_type=regen["subject_type"], subject_id=regen["subject_id"])
    if errors:
        raise ValueError("deterministic packet regeneration failed: " + "; ".join(errors))
    packet_id, subject_type, subject_id = packet_identity(packet_dir)
    if packet_id != manifest_subject.get("packet_id") or subject_type != manifest_subject.get("subject_type") or subject_id != manifest_subject.get("subject_id"):
        raise ValueError("packet identity does not match the manifest entry")
    symlinks = tree_symlinks(packet_dir)
    if symlinks:
        raise ValueError(f"audit packet contains symlink nodes: {symlinks[:3]}")
    child_errors = verify_child_handoff_exact(root, state, registry, context, regen, declared_relative=regen["child_handoff_relative_path"])
    if child_errors:
        raise ValueError("; ".join(child_errors))
    return {
        "subject_id": regen["subject_id"],
        "subject_type": regen["subject_type"],
        "packet_dir": packet_dir,
        "packet_relative_path": regen["shard_relative_path"],
        "child_handoff_relative_path": regen["child_handoff_relative_path"],
        "packet_id": packet_id,
    }


def resolve_audit_subject_authority(
    workspace: Path,
    state: dict[str, Any],
    registry: dict[str, Any],
    context: AuditContext,
    manifest_subject: dict[str, Any],
) -> dict[str, Any]:
    """Authorized subject authority (delegation / admission / historical replay).

    Runs the full chain -- packet regeneration, child-handoff exact-tree,
    symlink validation and invocation-receipt validation -- then returns the
    seven frozen facts.  The canonical prompt comes EXCLUSIVELY from
    <child_handoff_relative_path>/TASK.md; reading TASK.md from the packet
    directory is forbidden by construction.
    """
    expected = build_expected_audit_subject(workspace, state, registry, context, manifest_subject)
    packet_dir: Path = expected["packet_dir"]
    receipt_path = packet_dir / "execution" / "auditor_invocation.json"
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise ValueError(f"auditor invocation receipt is required before delegation: {expected['packet_relative_path']}")
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"auditor invocation receipt is invalid: {exc}") from exc
    packet_manifest = load_json(packet_dir / "input" / "input_manifest.json")
    receipt_errors = validate_invocation_receipt(receipt, packet_manifest)
    if receipt_errors:
        raise ValueError("auditor invocation receipt is invalid: " + "; ".join(receipt_errors))
    invocation_id = receipt.get("invocation_id")
    if not isinstance(invocation_id, str) or not invocation_id.strip():
        raise ValueError("auditor invocation receipt lacks an invocation id")
    child_task = Path(workspace) / expected["child_handoff_relative_path"] / "TASK.md"
    if child_task.is_symlink() or not child_task.is_file():
        raise ValueError(f"canonical prompt missing: {expected['child_handoff_relative_path']}/TASK.md")
    return {
        "subject_id": expected["subject_id"],
        "subject_type": expected["subject_type"],
        "packet_id": expected["packet_id"],
        "packet_relative_path": expected["packet_relative_path"],
        "child_handoff_relative_path": expected["child_handoff_relative_path"],
        "creator_invocation_id": invocation_id,
        "canonical_prompt": child_task.read_text(encoding="utf-8"),
    }
