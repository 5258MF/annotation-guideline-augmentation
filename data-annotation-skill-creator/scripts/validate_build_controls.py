"""Validate the Creator v4 build controls before final packaging."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

try:
    from .annotation_common import load_json, make_report, resolve_relative_path
    from .artifact_registry import load_registry, validate_registry
    from .build_state import validate_state
    from .quick_validate import validate_skill_detailed
except ImportError:  # pragma: no cover
    from annotation_common import load_json, make_report, resolve_relative_path
    from artifact_registry import load_registry, validate_registry
    from build_state import validate_state
    from quick_validate import validate_skill_detailed


def _paths(root: Path, registry: dict[str, Any]) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for item in registry.get("artifacts", []):
        if not isinstance(item, dict): continue
        # Round 4.3.3.2 §3: registry path problems are authority failures and
        # must surface — silently skipping them hides forged artifacts.
        try: result[item["artifact_type"]] = resolve_relative_path(root, item["path"], must_exist=True)
        except (OSError, TypeError, ValueError) as exc: raise ValueError(f"registry artifact {item.get('artifact_type')!r} unusable: {exc}") from exc
    return result


def validate_build_controls(workspace: str | Path, skill_path: str | Path) -> dict[str, Any]:
    root = Path(workspace).resolve(); errors: list[str] = []; warnings: list[str] = []; info: list[str] = []
    try: state = load_json(root / "build_state.json")
    except (OSError, UnicodeError, json.JSONDecodeError) as exc: return make_report([f"cannot read build state: {exc}"], [])
    state_report = validate_state(state); errors.extend(f"Build State: {x}" for x in state_report["errors"])
    try: registry = load_registry(root)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc: return make_report(errors + [f"cannot read Artifact Registry: {exc}"], [])
    registry_report = validate_registry(registry, root); errors.extend(f"Artifact Registry: {x}" for x in registry_report["errors"])
    # Round 4.3.3.1: the Run Request stays a live binding authority for the
    # whole build; legacy fixture workspaces without one are not Formal Runs.
    if not (root / "run_request.json").is_file() or (root / "run_request.json").is_symlink():
        errors.append("Run Request is mandatory for Formal Build Controls")
    else:
        from .run_request_authority import validate_run_request_bindings
        errors.extend(f"Run Request bindings: {x}" for x in validate_run_request_bindings(root, state, registry))
    if state.get("current_stage") not in {"finalize", "complete"}: errors.append("Build State must be at finalize or complete")
    if state.get("status") not in {"active", "complete"}: errors.append("Build State is not ready for release controls")
    paths = _paths(root, registry)
    if "dataset_task_contract" not in paths: errors.append("dataset_task_contract artifact is required")
    if "normalized_training" not in paths or "normalized_validation" not in paths: errors.append("normalized Training and Validation artifacts are required")
    if "evaluation_report" in paths:
        try:
            evaluation = load_json(paths["evaluation_report"])
            if evaluation.get("valid_run") is False or evaluation.get("primary_metric", {}).get("value") is None: warnings.append("final evaluation is unscored")
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc: errors.append(f"evaluation report is invalid: {exc}")
    skill = validate_skill_detailed(skill_path); errors.extend(f"Skill: {x}" for x in skill["errors"]); warnings.extend(skill["warnings"])
    # Unified v1 intentionally has no data-file hash contract.  The only
    # release identity is created by build_summary for the final ZIP.
    info.extend([
        "test_partition_registered=false",
        "unified_byte_copy_checked_by_loader=true",
        "subagent_delegation=framework-native-protocol",
    ])
    return make_report(errors, warnings, info)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument("workspace", type=Path); parser.add_argument("skill", type=Path)
    args = parser.parse_args()
    report = validate_build_controls(args.workspace, args.skill)
    print(json.dumps(report, ensure_ascii=False, indent=2)); raise SystemExit(0 if report["valid"] else 1)


if __name__ == "__main__": main()
