#!/usr/bin/env python3
"""
Skill Packager - Creates a distributable .zip archive of a Skill folder

Usage:
    python -m scripts.package_skill <path/to/skill-folder> [output-directory]
    python -m scripts.package_skill <generated-annotation-skill> [output-directory] --build-workspace <run>

Example:
    python -m scripts.package_skill skills/public/my-skill
    python -m scripts.package_skill skills/public/my-skill ./dist
"""

import argparse
import fnmatch
import json
import zipfile
from pathlib import Path
try:
    from .annotation_common import find_packaging_hazards
    from .quick_validate import validate_skill
    from .utils import parse_skill_md
except ImportError:  # Support direct script execution as well as ``python -m``.
    from annotation_common import find_packaging_hazards
    from quick_validate import validate_skill
    from utils import parse_skill_md

# Patterns to exclude when packaging skills.
EXCLUDE_DIRS = {"__pycache__", "node_modules", ".pytest_cache"}
EXCLUDE_GLOBS = {"*.pyc"}
EXCLUDE_FILES = {".DS_Store"}
ROOT_EXCLUDE_FILES = {"README.md"}
# Directories excluded only at the skill root (not when nested deeper).
ROOT_EXCLUDE_DIRS = {"dist", "docs", "runs", "tests"}


def should_exclude(rel_path: Path) -> bool:
    """Check if a path should be excluded from packaging."""
    parts = rel_path.parts
    if any(part in EXCLUDE_DIRS for part in parts):
        return True
    # rel_path is relative to skill_path.parent, so parts[0] is the skill
    # folder name and parts[1] (if present) is the first subdir.
    if len(parts) > 1 and parts[1] in ROOT_EXCLUDE_DIRS:
        return True
    if len(parts) == 2 and parts[1] in ROOT_EXCLUDE_FILES:
        return True
    name = rel_path.name
    if name in EXCLUDE_FILES:
        return True
    return any(fnmatch.fnmatch(name, pat) for pat in EXCLUDE_GLOBS)


def package_skill(skill_path, output_dir=None, build_workspace=None):
    """
    Package a Skill folder into an ordinary .zip archive.

    Args:
        skill_path: Path to the skill folder
        output_dir: Optional output directory for the .zip file (defaults to current directory)
        build_workspace: Required build workspace for generated Annotation Skills

    Returns:
        Path to the created .zip file, or None if error
    """
    supplied_path = Path(skill_path)
    if supplied_path.is_symlink():
        print(f"ERROR: Skill folder cannot be a symbolic link: {supplied_path}")
        return None
    skill_path = supplied_path.resolve()

    # Validate skill folder exists
    if not skill_path.exists():
        print(f"ERROR: Skill folder not found: {skill_path}")
        return None

    if not skill_path.is_dir():
        print(f"ERROR: Path is not a directory: {skill_path}")
        return None

    # Validate SKILL.md exists
    skill_md = skill_path / "SKILL.md"
    if not skill_md.exists():
        print(f"ERROR: SKILL.md not found in {skill_path}")
        return None

    annotation_markers = (
        skill_path / "references" / "annotation_rules.md",
        skill_path / "references" / "output_format.md",
        skill_path / "scripts" / "validate_output.py",
    )
    if any(path.exists() for path in annotation_markers):
        if build_workspace is None:
            print("ERROR: Generated Annotation Skills require --build-workspace controls before packaging")
            return None
        try:
            try:
                from .validate_build_controls import validate_build_controls
            except ImportError:
                from validate_build_controls import validate_build_controls
            controls = validate_build_controls(build_workspace, skill_path)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            print(f"ERROR: Cannot validate Annotation Skill build controls: {exc}")
            return None
        if not controls["valid"]:
            print("ERROR: Annotation Skill build controls failed:")
            for item in controls["errors"]:
                print(f"  - {item}")
            return None
        print("OK: Annotation Skill build controls passed")

    hazards = find_packaging_hazards(skill_path)
    if hazards:
        print("ERROR: Refusing to package unsafe Skill contents:")
        for hazard in hazards[:20]:
            print(f"  - {hazard}")
        return None

    # Run validation before packaging
    print("Validating skill...")
    valid, message = validate_skill(skill_path)
    if not valid:
        print(f"ERROR: Validation failed: {message}")
        print("   Please fix the validation errors before packaging.")
        return None
    print(f"OK: {message}\n")

    # Determine output location
    try:
        skill_name, _, _ = parse_skill_md(skill_path)
    except (OSError, ValueError) as exc:
        print(f"ERROR: Cannot determine Skill name: {exc}")
        return None
    if output_dir:
        output_path = Path(output_dir).resolve()
        output_path.mkdir(parents=True, exist_ok=True)
    else:
        output_path = Path.cwd()

    skill_filename = output_path / f"{skill_name}.zip"

    # Create an ordinary ZIP archive whose root directory matches the Skill name.
    try:
        with zipfile.ZipFile(skill_filename, 'w', zipfile.ZIP_DEFLATED) as zipf:
            # Walk through the skill directory, excluding build artifacts
            for file_path in sorted(skill_path.rglob('*'), key=lambda item: item.relative_to(skill_path).as_posix()):
                if not file_path.is_file():
                    continue
                arcname = Path(skill_name) / file_path.relative_to(skill_path)
                if should_exclude(arcname):
                    print(f"  Skipped: {arcname}")
                    continue
                info = zipfile.ZipInfo(arcname.as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                zipf.writestr(info, file_path.read_bytes())
                print(f"  Added: {arcname}")

        print(f"\nOK: Successfully packaged skill to: {skill_filename}")
        return skill_filename

    except Exception as e:
        print(f"ERROR: Error creating .zip file: {e}")
        return None


def main():
    parser = argparse.ArgumentParser(description="Validate and package a Skill as an ordinary ZIP archive")
    parser.add_argument("skill_path", type=Path)
    parser.add_argument("output_dir", type=Path, nargs="?")
    parser.add_argument("--build-workspace", type=Path)
    args = parser.parse_args()

    print(f"Packaging skill: {args.skill_path}")
    if args.output_dir:
        print(f"   Output directory: {args.output_dir}")
    print()

    result = package_skill(args.skill_path, args.output_dir, args.build_workspace)
    raise SystemExit(0 if result else 1)


if __name__ == "__main__":
    main()
