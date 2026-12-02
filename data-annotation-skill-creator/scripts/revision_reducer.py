"""Canonical Formal Revision Audit reduction and delta application."""
from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable

try:
    from .audit_reducer import _load_packet, derive_classification, validate_sample_decisions, validate_semantic_verdict
    from .semantic_induction import SEMANTIC_RULE_FIELDS, validate_semantic_rule
except ImportError:  # pragma: no cover
    from audit_reducer import _load_packet, derive_classification, validate_sample_decisions, validate_semantic_verdict
    from semantic_induction import SEMANTIC_RULE_FIELDS, validate_semantic_rule

SCHEMA = "creator-formal-revision-audit-v2"
ACTIONS = {"add", "replace", "retire"}
SAFE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
CANDIDATE_FIELDS = {"revision_id", "action", "source_rule_id", "candidate", "error_pattern_refs", "training_evidence_refs"}


CANDIDATE_PROPOSAL_FIELDS = set(SEMANTIC_RULE_FIELDS)


def _refs_error(prefix: str, field: str, refs: Any) -> str | None:
    if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or not ref for ref in refs) or refs != sorted(set(refs)):
        return f"{prefix}.{field} must be a non-empty sorted list of unique references"
    return None


def validate_revision_candidates(value: Any, previous_audit: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(value, dict) or set(value) != {"schema_version", "candidates"} or value.get("schema_version") != "creator-revision-candidates-v2":
        return ["revision_candidates must use the exact creator-revision-candidates-v2 schema"]
    candidates = value.get("candidates")
    if not isinstance(candidates, list): return ["revision_candidates.candidates must be an array"]
    previous = {rule.get("rule_id"): rule for rule in previous_audit.get("rules", [])} if isinstance(previous_audit, dict) else {}
    seen: set[str] = set(); targeted: set[str] = set()
    for index, item in enumerate(candidates):
        prefix = f"candidates[{index}]"
        if not isinstance(item, dict) or set(item) != CANDIDATE_FIELDS: errors.append(f"{prefix} has an invalid exact field set"); continue
        revision_id, action, source = item.get("revision_id"), item.get("action"), item.get("source_rule_id")
        if not isinstance(revision_id, str) or not SAFE_ID.fullmatch(revision_id) or revision_id in seen: errors.append(f"{prefix}.revision_id must be unique and safe")
        seen.add(revision_id)
        if action not in ACTIONS: errors.append(f"{prefix}.action is invalid")
        if action in {"replace", "retire"}:
            if source not in previous: errors.append(f"{prefix} references unknown source_rule_id")
            if source in targeted: errors.append(f"{prefix} conflicts with another delta for {source}")
            targeted.add(source)
            if action == "replace" and isinstance(previous.get(source), dict):
                source_version = previous[source].get("rule_version"); candidate_object = item.get("candidate")
                version_ok = isinstance(candidate_object, dict) and candidate_object.get("rule_id") == source and isinstance(candidate_object.get("rule_version"), int) and not isinstance(candidate_object["rule_version"], bool)
                if not version_ok or candidate_object["rule_version"] != source_version + 1: errors.append(f"{prefix} replace candidate must preserve source rule_id and set rule_version to {source_version!r} + 1")
        if action == "add" and source is not None: errors.append(f"{prefix} add must have null source_rule_id")
        if action == "retire" and item.get("candidate") is not None: errors.append(f"{prefix} retire candidate must be null")
        if action in {"add", "replace"}:
            if not isinstance(item.get("candidate"), dict): errors.append(f"{prefix} requires a candidate object")
            else:
                candidate_object = item["candidate"]
                if set(candidate_object) != CANDIDATE_PROPOSAL_FIELDS: errors.append(f"{prefix}.candidate must use the exact semantic-rule proposal schema")
                else: errors.extend(validate_semantic_rule(candidate_object, prefix=f"{prefix}.candidate", exact_fields=CANDIDATE_PROPOSAL_FIELDS))
                if action == "add":
                    version = candidate_object.get("rule_version")
                    if not isinstance(version, int) or isinstance(version, bool) or version != 1 or not isinstance(candidate_object.get("rule_id"), str) or not SAFE_ID.fullmatch(candidate_object["rule_id"]) or candidate_object["rule_id"] in previous:
                        errors.append(f"{prefix} add candidate must introduce a new safe rule_id with rule_version=1")
                targets = candidate_object.get("applicable_targets")
                if not isinstance(targets, list) or any(not isinstance(target, str) or not target for target in targets) or targets != sorted(set(targets)):
                    errors.append(f"{prefix}.candidate.applicable_targets must be a sorted list of unique non-empty target IDs")
        for field in ("error_pattern_refs", "training_evidence_refs"):
            message = _refs_error(prefix, field, item.get(field))
            if message: errors.append(message)
    return errors


def _reduce_one(packet_dir: Path, item: dict[str, Any], records: list[dict[str, Any]], task_contract: dict[str, Any], previous: dict[str, dict[str, Any]]) -> dict[str, Any]:
    receipt, verdict, rows = _load_packet(packet_dir)
    errors = validate_semantic_verdict(verdict, receipt, task_contract); trace = validate_sample_decisions(rows, records); errors.extend(trace["errors"])
    expected_subject_type = f"revision_{item['action']}"
    if receipt.get("subject_type") != expected_subject_type or receipt.get("subject_id") != item["revision_id"]: errors.append("revision packet identity does not match candidate")
    if errors: raise ValueError("invalid Revision Audit packet: " + "; ".join(errors))
    counts = trace["counts"]; denominator = counts["support"] + counts["counterexample"]; precision = round(counts["support"] / denominator, 12) if denominator else None; minimum_support = min(5, max(2, math.ceil(len(records) / 20)))
    decision = verdict["decision"]; admission_errors: list[str] = []
    if item["action"] == "retire":
        admitted = decision == "retire"
        published = None
    else:
        generalization = verdict.get("generalization_assessment") if isinstance(verdict.get("generalization_assessment"), dict) else {}
        generalizable = generalization.get("status") == "generalizable"
        admitted = decision in {"accepted", "accepted_with_scope"} and generalizable and precision is not None and precision >= 0.90 and counts["support"] >= minimum_support
        if decision in {"accepted", "accepted_with_scope"} and counts["support"] < minimum_support: admission_errors.append("minimum_support_not_met")
        if decision in {"accepted", "accepted_with_scope"} and (precision is None or precision < 0.90): admission_errors.append("minimum_precision_not_met")
        if decision in {"accepted", "accepted_with_scope"} and not generalizable: admission_errors.append("generalization_not_met")
        published = deepcopy(verdict["published_rule"]) if admitted else None
        if admitted and item["action"] == "add":
            proposal = item.get("candidate") or {}
            if published.get("rule_id") != proposal.get("rule_id") or published.get("rule_version") != 1:
                raise ValueError("add must publish exactly the proposed candidate identity (rule_id, rule_version=1)")
            if published.get("rule_id") in previous: raise ValueError("add must publish a new rule_id")
        if admitted and item["action"] == "replace":
            source = previous[item["source_rule_id"]]; expected_version = int(source["rule_version"]) + 1
            if published.get("rule_id") != item["source_rule_id"] or published.get("rule_version") != expected_version: raise ValueError("replace must preserve rule_id and increment version exactly")
    return {
        "revision_id": item["revision_id"], "action": item["action"], "source_rule_id": item["source_rule_id"],
        "subject_rule_id": item["candidate"].get("rule_id") if isinstance(item.get("candidate"), dict) else item["source_rule_id"],
        "auditor_decision": decision, "admitted": admitted, "published_rule": published, "generalization_assessment": verdict.get("generalization_assessment"),
        "support_count": counts["support"], "counterexample_count": counts["counterexample"], "out_of_scope_count": counts["out_of_scope"], "empirical_precision": precision,
        "support_sample_ids": [row["sample_id"] for row in rows if derive_classification(row["supporting_observations"], row["conflicting_observations"]) == "support"],
        "counterexample_sample_ids": [row["sample_id"] for row in rows if derive_classification(row["supporting_observations"], row["conflicting_observations"]) == "counterexample"],
        "out_of_scope_sample_ids": [row["sample_id"] for row in rows if derive_classification(row["supporting_observations"], row["conflicting_observations"]) == "out_of_scope"],
        "invocation_id": receipt["invocation_id"], "admission_errors": admission_errors,
    }


def reduce_revision_packets(packet_dirs: dict[str, Path], training_records: Iterable[dict[str, Any]], task_contract: dict[str, Any], previous_audit: dict[str, Any], revision_candidates: dict[str, Any], *, iteration: int) -> dict[str, Any]:
    errors = validate_revision_candidates(revision_candidates, previous_audit)
    if errors: raise ValueError("invalid revision candidates: " + "; ".join(errors))
    records = list(training_records); previous = {rule["rule_id"]: rule for rule in previous_audit["rules"]}; revisions: list[dict[str, Any]] = []
    expected_ids = {item["revision_id"] for item in revision_candidates["candidates"]}
    if set(packet_dirs) != expected_ids: raise ValueError("Revision Audit packet set does not match revision candidates")
    for item in sorted(revision_candidates["candidates"], key=lambda row: row["revision_id"]):
        revisions.append(_reduce_one(packet_dirs[item["revision_id"]], item, records, task_contract, previous))
    return {"schema_version": SCHEMA, "iteration": iteration, "base_iteration": iteration - 1, "training_record_count": len(records), "audit_policy": {"minimum_empirical_precision": 0.90, "minimum_support": "min(5,max(2,ceil(training_record_count/20)))", "out_of_scope_in_denominator": False, "retire_requires_explicit_semantic_decision": True, "generalization_required": True}, "revisions": revisions}


def _complete_formal_rule(published: dict[str, Any], revision: dict[str, Any]) -> dict[str, Any]:
    """Synthesize a complete Formal Audit rule from the Auditor semantic
    specification and the Formal Revision Audit row."""
    return {
        **{field: deepcopy(published[field]) for field in SEMANTIC_RULE_FIELDS},
        "scope": deepcopy(published["scope"]), "generalization_assessment": deepcopy(revision["generalization_assessment"]),
        "auditor_decision": revision["auditor_decision"], "formal_status": revision["auditor_decision"],
        "support_count": revision["support_count"], "counterexample_count": revision["counterexample_count"],
        "out_of_scope_count": revision["out_of_scope_count"], "empirical_precision": revision["empirical_precision"],
        "support_sample_ids": list(revision["support_sample_ids"]), "counterexample_sample_ids": list(revision["counterexample_sample_ids"]),
        "out_of_scope_sample_ids": list(revision["out_of_scope_sample_ids"]),
        "invocation_id": revision["invocation_id"], "admission_errors": list(revision["admission_errors"]),
    }


def apply_revision_delta(previous_audit: dict[str, Any], revision_audit: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(revision_audit, dict) or revision_audit.get("schema_version") != SCHEMA: raise ValueError("formal Revision Audit schema is invalid")
    revisions = revision_audit.get("revisions", [])
    if not any(revision.get("admitted") for revision in revisions if isinstance(revision, dict)):
        return deepcopy(previous_audit)
    result = deepcopy(previous_audit); rules = {rule["rule_id"]: deepcopy(rule) for rule in result.get("rules", [])}; targeted: set[str] = set()
    for revision in revisions:
        if not revision.get("admitted"): continue
        action, source = revision["action"], revision.get("source_rule_id")
        if action in {"replace", "retire"}:
            if source in targeted: raise ValueError("multiple admitted deltas target one source rule")
            targeted.add(source)
            if source not in rules: raise ValueError("admitted delta references unknown source rule")
        if action == "retire":
            if revision.get("auditor_decision") != "retire": raise ValueError("retire must be an explicit Auditor decision")
            rules.pop(source)
            continue
        published = revision.get("published_rule")
        if not isinstance(published, dict): raise ValueError("admitted add/replace requires reduced published_rule")
        complete_rule = _complete_formal_rule(published, revision)
        if action == "add":
            if published["rule_id"] in rules: raise ValueError("add duplicates an existing rule")
            rules[published["rule_id"]] = complete_rule
        elif action == "replace":
            rules[source] = complete_rule
        else: raise ValueError("unknown admitted revision action")
    result["iteration"] = revision_audit["iteration"]; result["training_record_count"] = revision_audit["training_record_count"]; result["audit_policy"] = {key: value for key, value in revision_audit["audit_policy"].items() if key != "retire_requires_explicit_semantic_decision"}; result["rules"] = [rules[key] for key in sorted(rules)]
    return result
