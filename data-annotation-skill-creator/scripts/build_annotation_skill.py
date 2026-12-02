"""Build one Annotation Skill deterministically from admitted authorities."""
from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path
from typing import Any

try:
    from .annotation_common import atomic_dump_json
    from .audited_scope import extract_audited_scope
    from .quick_validate import validate_skill_detailed
    from .semantic_induction import SEMANTIC_RULE_FIELDS
    from .task_contract import validate_task_contract
except ImportError:  # pragma: no cover
    from annotation_common import atomic_dump_json
    from audited_scope import extract_audited_scope
    from quick_validate import validate_skill_detailed
    from semantic_induction import SEMANTIC_RULE_FIELDS
    from task_contract import validate_task_contract

SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FORMAL_RULE_FIELDS = {*SEMANTIC_RULE_FIELDS, "scope", "generalization_assessment", "auditor_decision", "formal_status", "support_count", "counterexample_count", "out_of_scope_count", "empirical_precision", "support_sample_ids", "counterexample_sample_ids", "out_of_scope_sample_ids", "invocation_id", "admission_errors"}


def _skill_name(contract: dict[str, Any]) -> str:
    name = f"annotate-{contract['dataset_id']}"
    if len(name) > 64 or not SKILL_NAME.fullmatch(name): raise ValueError("annotate-<dataset_id> is not a valid Skill name")
    return name


def _target_slug(target: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", target).strip("-._").lower()
    if not slug:
        raise ValueError(f"target ID cannot be rendered as a reference filename: {target!r}")
    return slug


def _rule_reference_path(rule: dict[str, Any], target_files: dict[str, str]) -> str:
    kind = rule["rule_kind"]
    targets = rule["applicable_targets"]
    if kind in {"semantic_definition", "semantic_inclusion", "semantic_exclusion"} and len(targets) == 1:
        return target_files[targets[0]]
    if kind == "boundary": return "boundaries.md"
    if kind == "disambiguation": return "disambiguation.md"
    if kind == "composition": return "composition.md"
    if kind == "contextual_exception": return "contextual-exceptions.md"
    return "cross-target-rules.md"


def _render_rule(rule: dict[str, Any], contract: dict[str, Any]) -> tuple[list[str], int]:
    lines = [f"## {rule['rule_id']} — {rule['title']}", "", f"Rule kind: `{rule['rule_kind']}`", f"Applies to: {', '.join(f'`{item}`' for item in rule['applicable_targets'])}", "", "### Principle", "", rule["principle"], "", "### Decision conditions", ""]
    for item in rule["decision_conditions"]:
        lines.append(f"- **When:** {item['condition']} **Decision:** {item['decision']}")
    if rule["boundary_guidance"]:
        lines.extend(["", "### Boundary guidance", ""])
        lines.extend(f"- {item}" for item in rule["boundary_guidance"])
    if rule["formal_status"] == "accepted_with_scope":
        scope = extract_audited_scope(rule, contract)
        lines.extend(["", "### Audited scope", "", "Inclusion:"])
        lines.extend(f"- {item}" for item in scope["inclusion"])
        if scope["exclusion"]:
            lines.extend(["", "Exclusion:"])
            lines.extend(f"- {item}" for item in scope["exclusion"])
    examples = rule["representative_examples"]
    if examples:
        lines.extend(["", "### Representative contrasts", ""])
        for item in examples:
            lines.extend([f"- **Context:** {item['context']}", f"  - **Decision:** {item['decision']}", f"  - **Why:** {item['explanation']}"])
    lines.append("")
    return lines, len(examples)


def _rule_documents(audit: dict[str, Any], contract: dict[str, Any]) -> tuple[dict[str, str], list[str], int]:
    targets = list(contract.get("targets", []))
    slugs = [_target_slug(target) for target in targets]
    if len(slugs) != len(set(slugs)):
        raise ValueError("Task Contract target IDs collide after reference filename normalization")
    target_files = {target: f"targets/{slug}.md" for target, slug in zip(targets, slugs)}
    buckets: dict[str, list[str]] = {}
    compiled: list[str] = []
    example_count = 0
    for rule in audit.get("rules", []):
        if not isinstance(rule, dict) or set(rule) != FORMAL_RULE_FIELDS:
            raise ValueError("Formal Audit rule has an invalid exact field set")
        if rule["formal_status"] not in {"accepted", "accepted_with_scope"}:
            continue
        assessment = rule.get("generalization_assessment")
        if not isinstance(assessment, dict) or assessment.get("status") != "generalizable":
            raise ValueError("published Formal Audit rule must have generalization_assessment=generalizable")
        path = _rule_reference_path(rule, target_files)
        rendered, count = _render_rule(rule, contract)
        buckets.setdefault(path, []).extend(rendered)
        compiled.append(rule["rule_id"])
        example_count += count
    documents: dict[str, str] = {}
    for path, body in sorted(buckets.items()):
        title = Path(path).stem.replace("-", " ").replace("_", " ").title()
        if path.startswith("targets/"):
            target = next(target for target, target_path in target_files.items() if target_path == path)
            title = f"Target: {target}"
        documents[path] = "\n".join([f"# {title}", "", "These rules are semantic annotation guidance. Representative examples illustrate decisions; they do not define a closed vocabulary.", "", *body])
    index = [
        "# Annotation rules",
        "",
        "Use semantic/contextual reasoning from the linked rule documents. Do not turn representative examples into a closed lexicon, regex classifier, frequency threshold, or record-specific lookup table.",
        "",
    ]
    if documents:
        index.extend(["## Rule references", ""])
        index.extend(f"- [{path}]({path})" for path in sorted(documents))
        index.append("")
    else:
        index.extend(["No annotation rule passed the formal audit.", ""])
    documents["annotation_rules.md"] = "\n".join(index)
    return documents, compiled, example_count


def _output_format(contract: dict[str, Any]) -> str:
    rep = contract["output_representation"]
    targets = ", ".join(f"`{item}`" for item in contract["targets"])
    lines = ["# Output format", "", f"Allowed target IDs: {targets}.", "", "The output must satisfy this mechanical structure:", "", "```json", json.dumps(contract["public_output_contract"], ensure_ascii=False, indent=2), "```", ""]
    lines.extend(["Every output value has exactly one producer declared by the Task Contract:", ""])
    for binding in contract["immutable_bindings"]:
        lines.append(f"- `{binding['output_pointer']}` must exactly equal the record value at `{binding['input_pointer']}`.")
    out_pointer = rep["output_pointer"]
    if rep["kind"] == "inline_tagged_text":
        text_field = rep["source_text_field"]
        input_pointer = (contract.get("record_fields", {}).get("input_text", {}) or {}).get("pointer")
        lines.extend([
            f"- `{out_pointer}` rewrites `{text_field}`: encode spans as flat, non-overlapping XML-style elements whose tag name is the target ID (`tag_style={rep['tag_style']}`, `span_policy={rep['span_policy']}`).",
            f"- Spans are written in `{rep['ordering']}` of their positions inside `{text_field}`.",
        ])
        if input_pointer: lines.append(f"- The rewritten text is the record value at `{input_pointer}`.")
    else:
        bindings = "; ".join(f"`{name}` from unit role `{role}`" for name, role in rep["item_field_bindings"].items())
        lines.extend([
            f"- `{out_pointer}` is the declared unit array written in `{rep['ordering']}`.",
            f"- Each array element is produced from one predicted semantic unit and binds only its declared fields: {bindings}.",
        ])
    return "\n".join(lines)


def _skill_md(name: str, contract: dict[str, Any]) -> str:
    description = f"Annotate {contract['dataset_id']} records for the {contract['task_id']} task using the bundled output contract and validator."
    return f'''---
name: {name}
description: {description}
---

# Annotation workflow

Read `references/output_format.md` and `references/annotation_rules.md`, then follow the linked semantic rule references relevant to each supplied input record.

The published rules are the sole semantic authority. Representative examples explain semantic contrasts; they are not a closed vocabulary. Do not create or expand a lexicon, regex-based semantic classifier, frequency shortcut, or record-specific answer table unless the published rules explicitly define that mechanism.

Before delivery run:

```text
python -B scripts/validate_output.py --input INPUT --predictions PREDICTIONS --report REPORT
```

- Exit code `0`: deliver the mechanically valid predictions.
- Exit code `1`: repair only the reported records and rerun validation.
- Exit code `2`: stop because the validator invocation or contract failed.

If the same normalized non-empty issue list repeats, stop instead of repeating an ineffective repair. Deliver only after exit code `0`.
'''


def build_annotation_skill(contract: dict[str, Any], mechanical_manifest: dict[str, Any], formal_audit: dict[str, Any], validator: Path, harness: Path, output_dir: Path) -> dict[str, Any]:
    report = validate_task_contract(contract)
    if not report["valid"]: raise ValueError("invalid Task Contract: " + "; ".join(report["errors"]))
    if formal_audit.get("schema_version") != "creator-formal-rule-audit-v2": raise ValueError("Formal Audit schema is invalid")
    if mechanical_manifest.get("schema_version") != "creator-mechanical-manifest-v1": raise ValueError("Mechanical Manifest schema is invalid")
    for source, label in ((validator, "Dataset Validator"), (harness, "Validator Harness")):
        if source.is_symlink() or not source.is_file(): raise ValueError(f"{label} must be a non-symlink regular file")
    root = Path(output_dir)
    if root.exists(): raise ValueError("Skill output directory already exists")
    name = _skill_name(contract); rule_documents, compiled, examples_written = _rule_documents(formal_audit, contract)
    (root / "references").mkdir(parents=True); (root / "scripts").mkdir()
    (root / "SKILL.md").write_text(_skill_md(name, contract), encoding="utf-8", newline="\n")
    for relative, text in rule_documents.items():
        target = root / "references" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    (root / "references" / "output_format.md").write_text(_output_format(contract), encoding="utf-8", newline="\n")
    shutil.copyfile(validator, root / "scripts" / "dataset_validator.py"); shutil.copyfile(harness, root / "scripts" / "validate_output.py")
    validation = validate_skill_detailed(root)
    if not validation["valid"]: shutil.rmtree(root); raise ValueError("built Skill is invalid: " + "; ".join(validation["errors"]))
    return {"schema_version": "creator-rule-compilation-v2", "skill_name": name, "compiled_rule_ids": compiled, "rule_reference_files": sorted(rule_documents), "examples_written": examples_written}


def snapshot_tree(root: Path) -> dict[str, bytes]:
    root = Path(root)
    if root.is_symlink() or not root.is_dir(): raise ValueError("Skill tree must be a non-symlink directory")
    result: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink(): raise ValueError("Skill tree contains a symlink")
        if path.is_file(): result[path.relative_to(root).as_posix()] = path.read_bytes()
    return result


def trees_equal(left: Path, right: Path) -> bool: return snapshot_tree(left) == snapshot_tree(right)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument("--contract", type=Path, required=True); parser.add_argument("--manifest", type=Path, required=True); parser.add_argument("--audit", type=Path, required=True); parser.add_argument("--validator", type=Path, required=True); parser.add_argument("--harness", type=Path, required=True); parser.add_argument("--output", type=Path, required=True); parser.add_argument("--report", type=Path, required=True); args = parser.parse_args()
    try:
        result = build_annotation_skill(json.loads(args.contract.read_text(encoding="utf-8")), json.loads(args.manifest.read_text(encoding="utf-8")), json.loads(args.audit.read_text(encoding="utf-8")), args.validator, args.harness, args.output); atomic_dump_json(args.report, result)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc: parser.exit(2, f"Skill build failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__": main()
