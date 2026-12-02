"""Unique resolution authority for the State-current Formal Audit.

Every consumer that needs the current semantic rule state must call
`resolve_current_formal_audit()`; no other module may choose between
`rule_audit` and `revised_rule_audit` based on the build iteration.
Resolution fails closed unless the State pointer, the Registry producer
iteration and the Audit JSON iteration all agree on the current iteration.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from .annotation_common import load_json, resolve_relative_path
    from .artifact_registry import load_registry
    from .audit_reducer import FORMAL_AUDIT_SCHEMA
except ImportError:  # pragma: no cover
    from annotation_common import load_json, resolve_relative_path
    from artifact_registry import load_registry
    from audit_reducer import FORMAL_AUDIT_SCHEMA


def current_audit_kind(iteration: Any) -> str:
    """Map the build iteration to the single authoritative audit kind."""
    if not isinstance(iteration, int) or isinstance(iteration, bool) or iteration < 0:
        raise ValueError(f"build iteration is invalid: {iteration!r}")
    return "revised_rule_audit" if iteration > 0 else "rule_audit"


def resolve_current_formal_audit(workspace: Path, *, state: dict[str, Any] | None = None, registry: dict[str, Any] | None = None) -> tuple[dict[str, Any], str, Path]:
    """Return (audit_json, artifact_id, path) for the State-current Formal Audit."""
    root = Path(workspace)
    if state is None: state = load_json(root / "build_state.json")
    if not isinstance(state, dict): raise ValueError("build state must be an object")
    iteration_block = state.get("iteration"); current = iteration_block.get("current") if isinstance(iteration_block, dict) else None
    kind = current_audit_kind(current)
    artifacts_map = state.get("artifacts") if isinstance(state.get("artifacts"), dict) else {}
    aid = artifacts_map.get(kind)
    if not isinstance(aid, str) or not aid: raise ValueError(f"build state does not reference a registered {kind} at iteration {current!r}")
    if registry is None: registry = load_registry(root)
    entry = next((item for item in registry.get("artifacts", []) if isinstance(item, dict) and item.get("artifact_id") == aid), None)
    if not isinstance(entry, dict): raise ValueError(f"artifact {aid} referenced by build state is absent from the registry")
    if entry.get("artifact_type") != kind: raise ValueError(f"state pointer {aid} is {entry.get('artifact_type')!r}, expected {kind}")
    if entry.get("iteration") != current: raise ValueError(f"{kind} registry iteration {entry.get('iteration')!r} does not match build iteration {current!r}")
    try:
        path = resolve_relative_path(root, entry.get("path"), must_exist=True)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"registered {kind} path is invalid: {exc}") from exc
    if path.is_symlink() or not path.is_file(): raise ValueError(f"registered {kind} must be a non-symlink regular file")
    audit = load_json(path)
    if not isinstance(audit, dict) or audit.get("schema_version") != FORMAL_AUDIT_SCHEMA:
        raise ValueError(f"registered {kind} does not use schema {FORMAL_AUDIT_SCHEMA}")
    if audit.get("iteration") != current: raise ValueError(f"{kind} JSON iteration {audit.get('iteration')!r} does not match build iteration {current!r}")
    return audit, aid, path


def resolve_registered_artifact_for_iteration(workspace: Path, registry: dict[str, Any], artifact_type: str, iteration: Any, *, path_kind: str = "file") -> tuple[dict[str, Any], Path]:
    """Resolve the exactly-one registered artifact of (artifact_type, iteration); State pointers are not consulted."""
    root = Path(workspace)
    if not isinstance(iteration, int) or isinstance(iteration, bool) or iteration < 0:
        raise ValueError(f"{artifact_type} requested for an invalid iteration: {iteration!r}")
    matches = [item for item in registry.get("artifacts", []) if isinstance(item, dict) and item.get("artifact_type") == artifact_type and item.get("iteration") == iteration]
    if not matches:
        raise ValueError(f"no registered {artifact_type} artifact exists for v{iteration}")
    if len(matches) > 1:
        raise ValueError(f"multiple {artifact_type} artifacts are registered for v{iteration}")
    entry = matches[0]
    try:
        path = resolve_relative_path(root, entry.get("path"), must_exist=True)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"registered {artifact_type} path is invalid: {exc}") from exc
    if path.is_symlink() or (path_kind == "directory" and not path.is_dir()) or (path_kind != "directory" and not path.is_file()):
        raise ValueError(f"registered {artifact_type} must resolve to a non-symlink {path_kind}")
    return entry, path


def resolve_formal_audit_for_iteration(workspace: Path, registry: dict[str, Any], iteration: Any) -> tuple[dict[str, Any], str, Path]:
    """Historical/current Formal Audit authority by iteration: rule_audit@0, revised_rule_audit@N>0."""
    kind = current_audit_kind(iteration)
    entry, path = resolve_registered_artifact_for_iteration(workspace, registry, kind, iteration)
    audit = load_json(path)
    if not isinstance(audit, dict) or audit.get("schema_version") != FORMAL_AUDIT_SCHEMA:
        raise ValueError(f"registered {kind} does not use schema {FORMAL_AUDIT_SCHEMA}")
    if audit.get("iteration") != iteration: raise ValueError(f"{kind} JSON iteration {audit.get('iteration')!r} does not match requested iteration {iteration!r}")
    return audit, entry["artifact_id"], path
