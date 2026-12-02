"""Framework-neutral subagent delegation authority.

Creator owns *what* must be delegated, the exact handoff bytes, deterministic
delegation identities and the Query/Validator scratch geometry.  The current AI
framework owns *how* a fresh child/subagent is created.

The mechanical gate can prove that a child received the exact deterministic
handoff and wrote outputs into the declared workspace geometry. The parent
orchestrator is protocol-bound to use its framework's native subagent mechanism.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any


ORDINARY_STAGE_ROLES = {
    "rule_induction": "rule_inducer",
    "semantic_error_analysis": "error_analyst",
    "revision_induction": "rule_inducer",
}
AUDIT_STAGES = {"rule_audit", "revision_audit"}
SUBAGENT_STAGE_ROLES = {**ORDINARY_STAGE_ROLES, "rule_audit": "rule_auditor", "revision_audit": "rule_auditor", "validation_execution": "annotation_runner"}

SCRATCH_ROOT = "execution/subagent_scratch"
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]+$")


def is_subagent_stage(stage: Any) -> bool:
    return isinstance(stage, str) and stage in SUBAGENT_STAGE_ROLES


def stage_delegation_id(stage: str, iteration: int, role: str) -> str:
    if stage not in ORDINARY_STAGE_ROLES or ORDINARY_STAGE_ROLES[stage] != role:
        raise ValueError("stage/role is not an ordinary subagent stage")
    if not isinstance(iteration, int) or isinstance(iteration, bool) or iteration < 0:
        raise ValueError("delegation iteration must be a non-negative integer")
    return f"{stage}-v{iteration}-{role}"


def audit_delegation_id(stage: str, iteration: int, subject_id: str) -> str:
    if stage not in AUDIT_STAGES:
        raise ValueError("audit delegation stage must be rule_audit or revision_audit")
    if not isinstance(iteration, int) or isinstance(iteration, bool) or iteration < 0:
        raise ValueError("audit delegation iteration must be a non-negative integer")
    if not isinstance(subject_id, str) or not subject_id:
        raise ValueError("audit delegation subject_id must be non-empty")
    digest = hashlib.sha256(subject_id.encode("utf-8")).hexdigest()[:16]
    return f"{stage}-v{iteration}-rule_auditor-{digest}"


def scratch_relative(delegation_id: str) -> str:
    if not isinstance(delegation_id, str) or not _SAFE_ID.fullmatch(delegation_id):
        raise ValueError("delegation_id is not path-safe")
    return f"{SCRATCH_ROOT}/{delegation_id}"


def delegation_scratch(root: Path, delegation_id: str) -> Path:
    root = Path(root).resolve(strict=True)
    target = root / scratch_relative(delegation_id)
    resolved_parent = target.parent.resolve(strict=False)
    try:
        resolved_parent.relative_to(root)
    except ValueError as exc:
        raise ValueError("delegation scratch escapes workspace") from exc
    return target


def prepare_delegation_scratch(root: Path, delegation_id: str) -> Path:
    """Create the framework-neutral scratch used by one delegated child.

    Creation is idempotent.  Existing symlinks or non-directory components are
    rejected.  Query files created later by the child are intentionally kept.
    """
    target = delegation_scratch(root, delegation_id)
    for path in (target, target / "queries", target / "queries" / "requests", target / "queries" / "results"):
        if path.is_symlink():
            raise ValueError(f"delegation scratch path must not be a symlink: {path}")
        if path.exists() and not path.is_dir():
            raise ValueError(f"delegation scratch path must be a directory: {path}")
        path.mkdir(parents=True, exist_ok=True)
    return target


def validate_runtime_delegation_context(root: Path, delegation_id: str) -> dict[str, Any]:
    """Resolve one Query-capable delegated child from current State authority.

    This validates deterministic handoff/packet identity and scratch geometry.
    """
    from .annotation_common import load_json
    from .artifact_registry import load_registry

    root = Path(root).resolve(strict=True)
    state = load_json(root / "build_state.json")
    stage = state.get("current_stage")
    registry = load_registry(root)

    if stage in ORDINARY_STAGE_ROLES:
        from .semantic_handoff import build_expected_semantic_handoff, verify_semantic_handoff_exact

        role = ORDINARY_STAGE_ROLES[stage]
        iteration = state.get("iteration", {}).get("current")
        expected_id = stage_delegation_id(stage, iteration, role)
        if delegation_id != expected_id:
            raise ValueError("delegation_id does not match the current semantic handoff")
        if state.get("status") != "paused_for_handoff":
            raise ValueError("semantic delegation is not currently paused for handoff")
        expected = build_expected_semantic_handoff(root, state, registry)
        errors = verify_semantic_handoff_exact(root, expected)
        if errors:
            raise ValueError("deterministic semantic handoff validation failed: " + "; ".join(errors))
        scratch = prepare_delegation_scratch(root, delegation_id)
        return {
            "delegation_id": delegation_id,
            "stage": stage,
            "iteration": iteration,
            "role": role,
            "handoff_id": expected["binding"]["handoff_id"],
            "scratch": str(scratch),
        }

    if stage in AUDIT_STAGES:
        from .audit_delegation_authority import (
            build_expected_audit_subject,
            load_and_validate_fanout,
            resolve_audit_context,
        )

        context = resolve_audit_context(root, state, stage)
        _ctx, subjects = load_and_validate_fanout(root, state, registry, context)
        for subject in subjects:
            candidate_id = audit_delegation_id(stage, context.attempt_iteration, subject["subject_id"])
            if candidate_id != delegation_id:
                continue
            expected = build_expected_audit_subject(root, state, registry, context, subject)
            receipt = expected["packet_dir"] / "execution" / "auditor_invocation.json"
            if receipt.is_symlink() or not receipt.is_file():
                raise ValueError("audit delegation must be authorized before Query access")
            scratch = prepare_delegation_scratch(root, delegation_id)
            return {
                "delegation_id": delegation_id,
                "stage": stage,
                "iteration": context.attempt_iteration,
                "role": "rule_auditor",
                "subject_id": expected["subject_id"],
                "packet_id": expected["packet_id"],
                "scratch": str(scratch),
            }
        raise ValueError("delegation_id is not part of the current audit fan-out")

    if stage == "validation_execution":
        from .validation_sharding import load_and_verify_fanout

        manifest, _auth = load_and_verify_fanout(root, state, registry)
        for shard in manifest["shards"]:
            if shard.get("delegation_id") != delegation_id:
                continue
            scratch = prepare_delegation_scratch(root, delegation_id)
            return {
                "delegation_id": delegation_id,
                "stage": stage,
                "iteration": manifest["iteration"],
                "role": "annotation_runner",
                "shard_id": shard["shard_id"],
                "scratch": str(scratch),
            }
        raise ValueError("delegation_id is not part of the current Validation fan-out")

    raise ValueError("current stage does not expose a subagent delegation context")
