"""Stage, independently verify, and atomically promote final build outputs."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

try:
    from .annotation_common import atomic_dump_json, load_json, resolve_relative_path
    from .build_summary import build_summary
    from .build_annotation_skill import snapshot_tree
    from .package_skill import package_skill
    from .quick_validate import validate_skill_detailed
    from .select_best_version import select_best_from_registry
    from .validate_build_controls import validate_build_controls
except ImportError:  # pragma: no cover
    from annotation_common import atomic_dump_json, load_json, resolve_relative_path
    from build_summary import build_summary
    from build_annotation_skill import snapshot_tree
    from package_skill import package_skill
    from quick_validate import validate_skill_detailed
    from select_best_version import select_best_from_registry
    from validate_build_controls import validate_build_controls

KINDS = {"version_selection", "frozen_skill", "zip", "build_summary"}
CANONICAL = {"version_selection": "version_selection.json", "frozen_skill": "frozen_skill", "zip": "annotation_skill.zip", "build_summary": "build_summary.json"}


def _copy_tree_exact(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_dir(): raise ValueError("selected Skill must be a non-symlink directory")
    if any(path.is_symlink() for path in source.rglob("*")): raise ValueError("selected Skill contains a symlink")
    shutil.copytree(source, target)


def _package(skill: Path, output: Path, workspace: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        built = package_skill(skill, Path(temporary), workspace)
        if built is None: raise ValueError("deterministic Skill packaging failed")
        shutil.copyfile(built, output)


def stage_finalize(workspace: Path, staging: Path) -> list[dict[str, str]]:
    root = Path(workspace).resolve(strict=True); target = Path(staging)
    if target.exists(): raise ValueError("Finalize staging directory already exists")
    target.mkdir(parents=True)
    try:
        selection = select_best_from_registry(root); atomic_dump_json(target / CANONICAL["version_selection"], selection)
        selected = resolve_relative_path(root, selection["selected_skill_path"], must_exist=True); _copy_tree_exact(selected, target / CANONICAL["frozen_skill"])
        skill_report = validate_skill_detailed(target / CANONICAL["frozen_skill"])
        if not skill_report["valid"]: raise ValueError("frozen Skill quick_validate failed: " + "; ".join(skill_report["errors"]))
        controls = validate_build_controls(root, target / CANONICAL["frozen_skill"])
        if not controls["valid"]: raise ValueError("build controls failed: " + "; ".join(controls["errors"]))
        _package(target / CANONICAL["frozen_skill"], target / CANONICAL["zip"], root)
        atomic_dump_json(target / CANONICAL["build_summary"], build_summary(target / CANONICAL["zip"]))
    except Exception:
        shutil.rmtree(target, ignore_errors=True); raise
    return [{"kind": kind, "path": (target / name).relative_to(root).as_posix()} for kind, name in CANONICAL.items()]


def validate_staged_finalize(workspace: Path, descriptors: list[dict[str, Any]]) -> list[str]:
    root = Path(workspace).resolve(strict=True); errors: list[str] = []
    by_kind = {item.get("kind"): item for item in descriptors if isinstance(item, dict)}
    if set(by_kind) != KINDS or len(descriptors) != 4: return ["Finalize staged artifacts must be the exact four-kind set"]
    paths: dict[str, Path] = {}
    for kind in KINDS:
        try:
            path = resolve_relative_path(root, by_kind[kind].get("path"), must_exist=True)
            path.relative_to(root / "staging" / "finalize")
            if path.is_symlink(): raise ValueError("symlink is not allowed")
            paths[kind] = path
        except (OSError, TypeError, ValueError) as exc: errors.append(f"staged {kind} is invalid: {exc}")
    if errors: return errors
    try:
        expected_selection = select_best_from_registry(root)
        if load_json(paths["version_selection"]) != expected_selection: errors.append("version_selection differs from independent recomputation")
        selected = resolve_relative_path(root, expected_selection["selected_skill_path"], must_exist=True)
        if snapshot_tree(selected) != snapshot_tree(paths["frozen_skill"]): errors.append("frozen_skill differs from selected Skill")
        validation = validate_skill_detailed(paths["frozen_skill"])
        if not validation["valid"]: errors.extend(f"frozen Skill: {item}" for item in validation["errors"])
        controls = validate_build_controls(root, paths["frozen_skill"])
        if not controls["valid"]: errors.extend(f"build controls: {item}" for item in controls["errors"])
        with tempfile.TemporaryDirectory(dir=root / "staging") as temporary:
            rebuilt = Path(temporary) / "rebuilt.zip"; _package(paths["frozen_skill"], rebuilt, root)
            if rebuilt.read_bytes() != paths["zip"].read_bytes(): errors.append("submitted ZIP differs from deterministic rebuild")
        expected_summary = build_summary(paths["zip"])
        if load_json(paths["build_summary"]) != expected_summary: errors.append("build_summary differs from ZIP fingerprint recomputation")
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc: errors.append(f"Finalize authority recomputation failed: {exc}")
    return errors


def promote_staged_finalize(workspace: Path, descriptors: list[dict[str, Any]]) -> list[dict[str, str]]:
    root = Path(workspace).resolve(strict=True); errors = validate_staged_finalize(root, descriptors)
    if errors: raise ValueError("Finalize Gate failed: " + "; ".join(errors))
    by_kind = {item["kind"]: resolve_relative_path(root, item["path"], must_exist=True) for item in descriptors}; canonical = root / "final"; promotion = root / ".final.promoting"
    if canonical.exists() or promotion.exists(): raise ValueError("canonical Finalize target already exists")
    promotion.mkdir()
    try:
        for kind, name in CANONICAL.items():
            source, target = by_kind[kind], promotion / name
            if source.is_dir(): _copy_tree_exact(source, target)
            else: shutil.copyfile(source, target)
        os.replace(promotion, canonical)
    except Exception:
        shutil.rmtree(promotion, ignore_errors=True); shutil.rmtree(canonical, ignore_errors=True); raise
    staging_root = root / "staging" / "finalize"; shutil.rmtree(staging_root, ignore_errors=True)
    return [{"kind": kind, "path": (canonical / name).relative_to(root).as_posix()} for kind, name in CANONICAL.items()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument("workspace", type=Path); parser.add_argument("--staging", default="staging/finalize"); parser.add_argument("--result", type=Path, required=True); args = parser.parse_args()
    try:
        root = args.workspace.resolve(strict=True); descriptors = stage_finalize(root, resolve_relative_path(root, args.staging, must_exist=False)); result = {"schema_version": "creator-stage-result-v1", "stage": "finalize", "role": "orchestrator", "status": "completed", "checks": ["fixed_finalize_staged"], "unresolved_questions": [], "artifacts": descriptors, "next_stage": "complete"}; atomic_dump_json(args.result, result)
    except (OSError, UnicodeError, ValueError) as exc: parser.exit(2, f"Finalize staging failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__": main()
