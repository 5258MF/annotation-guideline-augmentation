"""Exact schemas for Training-only semantic induction artifacts."""
from __future__ import annotations

import re
from typing import Any

SEMANTIC_DOSSIER_SCHEMA = "creator-induction-dossier-v1"
CANDIDATE_RULE_SCHEMA = "creator-rule-candidates-v2"
AUDIT_RULE_SCHEMA = "creator-formal-rule-audit-v2"
KNOWLEDGE_KINDS = {"semantic_annotation"}
SUGGESTED_RULE_KINDS = {
    "semantic_definition", "semantic_inclusion", "semantic_exclusion", "disambiguation",
    "boundary", "composition", "contextual_exception",
}
SAFE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
DOSSIER_FIELDS = {"schema_version", "queries", "subpatterns", "evidence", "contrasts", "investigations", "unresolved", "no_generalizable_pattern_findings"}
CONDITION_FIELDS = {"condition", "decision"}
EXAMPLE_FIELDS = {"context", "decision", "explanation"}
SEMANTIC_RULE_FIELDS = {
    "rule_id", "rule_version", "knowledge_kind", "rule_kind", "title", "principle",
    "decision_conditions", "boundary_guidance", "representative_examples", "applicable_targets",
}
CANDIDATE_FIELDS = {*SEMANTIC_RULE_FIELDS, "dossier_refs", "status"}


def _non_empty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_semantic_rule(
    rule: Any,
    *,
    prefix: str = "rule",
    targets: set[str] | None = None,
    exact_fields: set[str] | None = None,
) -> list[str]:
    """Validate one structured semantic specification unit.

    Fixed code validates shape and bounded examples only. Whether the prose is
    genuinely semantic/generalizable remains a Rule Auditor judgment.
    """
    expected = exact_fields or SEMANTIC_RULE_FIELDS
    if not isinstance(rule, dict) or set(rule) != expected:
        return [f"{prefix} has an invalid exact semantic-rule field set"]
    errors: list[str] = []
    rule_id = rule.get("rule_id")
    if not isinstance(rule_id, str) or not SAFE_ID.fullmatch(rule_id):
        errors.append(f"{prefix}.rule_id must be safe")
    version = rule.get("rule_version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        errors.append(f"{prefix}.rule_version must be a positive integer")
    if rule.get("knowledge_kind") not in KNOWLEDGE_KINDS:
        errors.append(f"{prefix}.knowledge_kind is invalid")
    rule_kind = rule.get("rule_kind")
    if not isinstance(rule_kind, str) or not SAFE_ID.fullmatch(rule_kind):
        errors.append(f"{prefix}.rule_kind must be a non-empty safe semantic category ID")
    for field in ("title", "principle"):
        if not _non_empty_text(rule.get(field)):
            errors.append(f"{prefix}.{field} must be non-empty")
    conditions = rule.get("decision_conditions")
    if not isinstance(conditions, list) or not conditions:
        errors.append(f"{prefix}.decision_conditions must be a non-empty array")
    else:
        for index, item in enumerate(conditions):
            if not isinstance(item, dict) or set(item) != CONDITION_FIELDS:
                errors.append(f"{prefix}.decision_conditions[{index}] must contain exactly {sorted(CONDITION_FIELDS)}")
                continue
            if not _non_empty_text(item.get("condition")) or not _non_empty_text(item.get("decision")):
                errors.append(f"{prefix}.decision_conditions[{index}] values must be non-empty")
    guidance = rule.get("boundary_guidance")
    if not isinstance(guidance, list) or any(not _non_empty_text(item) for item in guidance):
        errors.append(f"{prefix}.boundary_guidance must be an array of non-empty strings")
    elif len(guidance) != len(set(guidance)):
        errors.append(f"{prefix}.boundary_guidance must be unique")
    examples = rule.get("representative_examples")
    if not isinstance(examples, list):
        errors.append(f"{prefix}.representative_examples must be an array")
    else:
        for index, item in enumerate(examples):
            if not isinstance(item, dict) or set(item) != EXAMPLE_FIELDS:
                errors.append(f"{prefix}.representative_examples[{index}] must contain exactly {sorted(EXAMPLE_FIELDS)}")
                continue
            if any(not _non_empty_text(item.get(field)) for field in EXAMPLE_FIELDS):
                errors.append(f"{prefix}.representative_examples[{index}] values must be non-empty")
    applicable = rule.get("applicable_targets")
    if not isinstance(applicable, list) or not applicable or applicable != sorted(applicable) or len(applicable) != len(set(applicable)):
        errors.append(f"{prefix}.applicable_targets must be sorted unique IDs")
    elif targets is not None and not set(applicable) <= targets:
        errors.append(f"{prefix}.applicable_targets contains unknown target")
    return errors


def extract_rules(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict) and set(value) == {"schema_version", "rules"} and isinstance(value.get("rules"), list): return value["rules"]
    raise ValueError("rule candidates must be an exact object containing schema_version and rules")


def validate_induction_dossier(value: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(value, dict) or set(value) != DOSSIER_FIELDS: return {"valid": False, "errors": ["induction dossier has an invalid exact field set"], "warnings": [], "info": []}
    if value.get("schema_version") != SEMANTIC_DOSSIER_SCHEMA: errors.append(f"schema_version must be {SEMANTIC_DOSSIER_SCHEMA}")
    for field in DOSSIER_FIELDS - {"schema_version"}:
        if not isinstance(value.get(field), list): errors.append(f"{field} must be an array")
    return {"valid": not errors, "errors": errors, "warnings": [], "info": []}


def validate_rule_candidates(value: Any, *, targets: set[str] | None = None, dossier: dict[str, Any] | None = None) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(value, dict) or set(value) != {"schema_version", "rules"} or value.get("schema_version") != CANDIDATE_RULE_SCHEMA: return {"valid": False, "errors": [f"rule candidates must use exact {CANDIDATE_RULE_SCHEMA}"], "warnings": [], "info": []}
    rules = value.get("rules")
    if not isinstance(rules, list): return {"valid": False, "errors": ["rules must be an array"], "warnings": [], "info": []}
    reference_ids: set[str] = set()
    if isinstance(dossier, dict):
        for field in DOSSIER_FIELDS - {"schema_version"}:
            for item in dossier.get(field, []) if isinstance(dossier.get(field), list) else []:
                if isinstance(item, dict) and isinstance(item.get("id"), str): reference_ids.add(item["id"])
    seen: set[str] = set()
    for index, rule in enumerate(rules):
        prefix = f"rules[{index}]"
        if not isinstance(rule, dict) or set(rule) != CANDIDATE_FIELDS: errors.append(f"{prefix} has an invalid exact field set"); continue
        errors.extend(validate_semantic_rule(rule, prefix=prefix, targets=targets, exact_fields=CANDIDATE_FIELDS))
        rule_id = rule.get("rule_id")
        if isinstance(rule_id, str) and rule_id in seen: errors.append(f"{prefix}.rule_id must be unique and safe")
        seen.add(rule_id)
        if rule.get("rule_version") != 1: errors.append(f"{prefix}.rule_version must be 1")
        refs = rule.get("dossier_refs")
        if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or not ref for ref in refs) or len(refs) != len(set(refs)): errors.append(f"{prefix}.dossier_refs must be unique non-empty IDs")
        elif dossier is not None and not set(refs) <= reference_ids: errors.append(f"{prefix}.dossier_refs contains unknown dossier ID")
        if rule.get("status") != "needs_review": errors.append(f"{prefix}.status must be needs_review before Audit")
    ids = [rule.get("rule_id") for rule in rules if isinstance(rule, dict)]
    if ids != sorted(ids): errors.append("rules must be sorted by rule_id")
    return {"valid": not errors, "errors": errors, "warnings": [], "info": [f"rule_count={len(rules)}"]}
