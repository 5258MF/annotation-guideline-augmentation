"""Validate the Creator Skill and the frozen external-Plugin Skill layout."""

from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path
from typing import Any

try:
    from .annotation_common import find_absolute_paths, find_packaging_hazards, make_report
    from .validator_contract import run_dataset_validator_self_test, validate_dataset_validator_source
    class SkillValidatorLayout:
        INVALID_SKILL = "invalid"
        NEW_PLUGIN_SKILL = "new_plugin"
    def classify_skill_validator_layout(root: Path) -> str:
        if not (root / "scripts" / "validate_output.py").is_file(): return SkillValidatorLayout.INVALID_SKILL
        return SkillValidatorLayout.NEW_PLUGIN_SKILL if (root / "scripts" / "dataset_validator.py").is_file() else SkillValidatorLayout.INVALID_SKILL
except ImportError:
    from annotation_common import find_absolute_paths, find_packaging_hazards, make_report
    from validator_contract import run_dataset_validator_self_test, validate_dataset_validator_source
    class SkillValidatorLayout:
        INVALID_SKILL = "invalid"
        NEW_PLUGIN_SKILL = "new_plugin"
    def classify_skill_validator_layout(root: Path) -> str:
        if not (root / "scripts" / "validate_output.py").is_file(): return SkillValidatorLayout.INVALID_SKILL
        return SkillValidatorLayout.NEW_PLUGIN_SKILL if (root / "scripts" / "dataset_validator.py").is_file() else SkillValidatorLayout.INVALID_SKILL


NAME_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
WINDOWS_ABSOLUTE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]:[\\/]|\\\\)[^\s`\"'<>]+")
POSIX_ABSOLUTE = re.compile(r"(?<![A-Za-z0-9_.`])/(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+")
EVIDENCE_MARKERS = {
    "rule_evidence", "support_example_ids", "counterexample_ids", "decision_reason",
    "build_manifest", "zip_sha256", "audited_at",
    "counterexample_search", "rule_compilation", "compiled_rule_ids", "example_policy",
    "evaluation_report", "dataset_registration", "version_selection", "revision_record",
    "material_ambiguity_review", "label_guidance",
    "semantic_dossier", "contrast_packs", "semantic_resolutions",
    "resolution_refs", "target_guidance", "build_state", "stage_result",
    "error_report", "revision_evidence", "revision_requests", "training_counterexample_search",
}
PROHIBITED_TOP_LEVEL = {"metadata", "evals", "gold", "runs", "source_data", "tests"}


def parse_frontmatter(content: str) -> tuple[dict[str, str], str]:
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("missing opening YAML frontmatter delimiter")
    try:
        end = next(index for index, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration as exc:
        raise ValueError("missing closing YAML frontmatter delimiter") from exc
    values: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        if line.startswith((" ", "\t")) or ":" not in line:
            raise ValueError("frontmatter must use simple key: value entries")
        key, value = line.split(":", 1)
        key = key.strip()
        if key in values:
            raise ValueError(f"duplicate frontmatter key: {key}")
        values[key] = value.strip().strip('"').strip("'")
    return values, "\n".join(lines[end + 1:])


def text_absolute_paths(text: str) -> list[str]:
    return sorted(set(WINDOWS_ABSOLUTE.findall(text) + POSIX_ABSOLUTE.findall(text)))


def python_absolute_paths(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    findings: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            findings.extend(text_absolute_paths(node.value))
    return sorted(set(findings))


def validate_annotation_skill(root: Path, content: str, errors: list[str], warnings: list[str], info: list[str]) -> None:
    required = {
        "references/annotation_rules.md",
        "references/output_format.md",
        "scripts/validate_output.py",
    }
    for relative in sorted(required):
        if not (root / relative).is_file():
            errors.append(f"Generated Annotation Skill is missing {relative}")
    for name in sorted(PROHIBITED_TOP_LEVEL):
        if (root / name).exists():
            errors.append(f"Generated Annotation Skill contains prohibited path: {name}")

    allowed_top = {"SKILL.md", "references", "scripts"}
    extra_top = sorted(path.name for path in root.iterdir() if path.name not in allowed_top and path.name != "__pycache__")
    if extra_top:
        errors.append(f"Generated Annotation Skill contains unexpected top-level entries: {extra_top}")
    references = root / "references"
    if references.is_dir():
        invalid_refs = sorted(
            path.relative_to(references).as_posix()
            for path in references.rglob("*")
            if path.is_file() and path.suffix.lower() != ".md"
        )
        if invalid_refs:
            errors.append(f"Generated Annotation Skill references must be Markdown files: {invalid_refs}")
    scripts = root / "scripts"
    if scripts.is_dir():
        extra_scripts = sorted(path.name for path in scripts.iterdir() if path.is_file() and path.name not in {"validate_output.py", "dataset_validator.py"})
        if extra_scripts:
            errors.append(f"Generated Annotation Skill contains unexpected scripts: {extra_scripts}")

    lowered = content.lower()
    for token in ("scripts/validate_output.py", "--input", "--predictions", "--report"):
        if token.lower() not in lowered:
            errors.append(f"SKILL.md must require runtime Validator token: {token}")
    for code in ("0", "1", "2"):
        if f"exit code `{code}`" not in lowered:
            errors.append(f"SKILL.md must define behavior for exit code `{code}`")
    no_progress = (
        ("same normalized" in lowered and "issue" in lowered)
        or ("相同" in content and "错误列表" in content)
    )
    valid_delivery = "deliver" in lowered or "交付" in content
    if not no_progress or not valid_delivery:
        errors.append("SKILL.md must define repeated-error stopping and valid-only delivery")

    all_text: list[tuple[Path, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        all_text.append((path, text))
        if path.suffix.lower() in {".md", ".json", ".jsonl", ".txt"}:
            absolute = text_absolute_paths(text)
        elif path.suffix.lower() == ".py":
            try:
                absolute = python_absolute_paths(path)
            except SyntaxError as exc:
                errors.append(f"Python syntax error in {path.relative_to(root).as_posix()}: {exc}")
                absolute = []
        else:
            absolute = []
        if absolute:
            errors.append(f"{path.relative_to(root).as_posix()} contains absolute paths: {absolute[:3]}")
    combined = "\n".join(text.lower() for _, text in all_text)
    leaked = sorted(marker for marker in EVIDENCE_MARKERS if marker in combined)
    if leaked:
        errors.append(f"Generated Annotation Skill contains build/evidence markers: {leaked}")

    layout = classify_skill_validator_layout(root)
    if layout == SkillValidatorLayout.INVALID_SKILL:
        errors.append("Generated Annotation Skill has an invalid Validator script layout")
    validator = root / "scripts" / "validate_output.py"
    plugin = root / "scripts" / "dataset_validator.py"
    if layout == SkillValidatorLayout.NEW_PLUGIN_SKILL:
        errors.extend(f"Dataset Validator: {item}" for item in validate_dataset_validator_source(plugin))
        try:
            canonical = Path(__file__).with_name("validator_harness.py")
            if validator.read_bytes() != canonical.read_bytes():
                errors.append("Skill validate_output.py differs from Creator canonical Harness")
        except OSError as exc:
            errors.append(f"Cannot compare Skill Harness: {exc}")
        check = run_dataset_validator_self_test(plugin, harness_source=validator)
        if not check["valid"]:
            errors.extend(f"Dataset Validator self-test contract: {item}" for item in check["errors"])
        else:
            info.append("Dataset Validator self-test v2 passed")
    elif layout != SkillValidatorLayout.NEW_PLUGIN_SKILL:
        errors.append("Generated Annotation Skill must use the external Dataset Validator Plugin layout")
    info.append("Generated Annotation Skill checks applied")


def validate_skill_detailed(skill_path: str | Path) -> dict[str, Any]:
    supplied = Path(skill_path)
    if supplied.is_symlink():
        return make_report(["Skill root cannot be a symbolic link"], [])
    root = supplied.resolve()
    errors: list[str] = []
    warnings: list[str] = []
    info: list[str] = []
    if not root.is_dir():
        return make_report([f"Skill directory not found: {root}"], warnings)
    skill_md = root / "SKILL.md"
    if not skill_md.is_file():
        return make_report(["SKILL.md not found"], warnings)
    try:
        content = skill_md.read_text(encoding="utf-8")
        frontmatter, _ = parse_frontmatter(content)
    except (OSError, UnicodeError, ValueError) as exc:
        return make_report([f"Invalid SKILL.md: {exc}"], warnings)
    unexpected = sorted(set(frontmatter) - {"name", "description"})
    if unexpected:
        errors.append(f"Unexpected frontmatter keys: {', '.join(unexpected)}")
    name = frontmatter.get("name", "")
    description = frontmatter.get("description", "")
    if not NAME_PATTERN.fullmatch(name) or len(name) > 64:
        errors.append("name must be kebab-case and at most 64 characters")
    if not description or len(description) > 1024 or "<" in description or ">" in description:
        errors.append("description must be non-empty, at most 1024 characters, and contain no angle brackets")
    lines = content.count("\n") + 1
    if lines > 500:
        warnings.append(f"SKILL.md has {lines} lines; keep it below 500")

    hazards = find_packaging_hazards(root)
    errors.extend(f"Packaging hazard: {hazard}" for hazard in hazards)
    annotation_markers = [
        root / "scripts" / "validate_output.py",
        root / "references" / "annotation_rules.md",
        root / "references" / "output_format.md",
    ]
    if any(path.exists() for path in annotation_markers):
        validate_annotation_skill(root, content, errors, warnings, info)
    else:
        info.append("Generic Skill checks applied")
    return make_report(errors, warnings, info)


def validate_skill(skill_path: str | Path) -> tuple[bool, str]:
    report = validate_skill_detailed(skill_path)
    if report["valid"]:
        suffix = f" ({len(report['warnings'])} warning(s))" if report["warnings"] else ""
        return True, f"Skill is valid{suffix}!"
    return False, "; ".join(report["errors"])


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate a Skill directory")
    parser.add_argument("skill_directory", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = validate_skill_detailed(args.skill_directory)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for severity in ("errors", "warnings", "info"):
            for message in report[severity]:
                print(f"{severity[:-1].upper()}: {message}")
        print("Skill is valid!" if report["valid"] else "Skill is invalid.")
    raise SystemExit(0 if report["valid"] else 1)


if __name__ == "__main__":
    main()
