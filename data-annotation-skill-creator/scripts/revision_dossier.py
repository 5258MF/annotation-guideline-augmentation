"""creator-revision-dossier-v1 schema, candidate lineage and packet slices.

The dossier is the Training-evidence authority of a Revision Induction round.
Every evidence item must replay through the fixed Query Engine against the
registered normalized Training; requests are investigation triggers resolved
against the abstract diagnostic projection, never evidence themselves.
"""
from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

try:
    from .query_protocol import execute_query, validate_request
    from .semantic_induction import SAFE_ID
except ImportError:  # pragma: no cover
    from query_protocol import execute_query, validate_request
    from semantic_induction import SAFE_ID

SCHEMA = "creator-revision-dossier-v1"
SLICE_SCHEMA = "creator-revision-audit-dossier-slice-v2"
DOSSIER_FIELDS = {"schema_version", "diagnostic_pattern_ids", "training_evidence", "unresolved", "no_publishable_revision_findings"}
EVIDENCE_FIELDS = {"evidence_id", "pattern_ids", "request_id", "query", "result"}
NO_PUBLISHABLE_FINDING_FIELDS = {"pattern_id", "training_evidence_refs", "reason"}


def validate_revision_dossier(dossier: Any, projection: Any, training_records: list[dict[str, Any]], capabilities: dict[str, Any], contract: dict[str, Any]) -> list[str]:
    if not isinstance(dossier, dict) or set(dossier) != DOSSIER_FIELDS:
        return [f"revision dossier must use the exact {SCHEMA} schema"]
    errors: list[str] = []
    if dossier.get("schema_version") != SCHEMA: errors.append(f"revision dossier schema_version must be {SCHEMA}")
    for field in ("unresolved", "no_publishable_revision_findings"):
        if not isinstance(dossier.get(field), list): errors.append(f"revision dossier.{field} must be an array")
    projection_patterns: dict[str, dict[str, Any]] = {}
    projection_requests: dict[str, list[dict[str, Any]]] = {}
    if isinstance(projection, dict):
        for item in projection.get("patterns", []) if isinstance(projection.get("patterns"), list) else []:
            if isinstance(item, dict) and isinstance(item.get("pattern_id"), str): projection_patterns[item["pattern_id"]] = item
        for item in projection.get("training_investigation_requests", []) if isinstance(projection.get("training_investigation_requests"), list) else []:
            if isinstance(item, dict) and isinstance(item.get("request_id"), str): projection_requests.setdefault(item["request_id"], []).append(item)
    else:
        errors.append("diagnostic projection is required to resolve dossier evidence")
    pattern_ids = dossier.get("diagnostic_pattern_ids")
    if not isinstance(pattern_ids, list) or not pattern_ids or any(not isinstance(item, str) for item in pattern_ids):
        errors.append("revision dossier.diagnostic_pattern_ids must be a non-empty string array")
    elif pattern_ids != sorted(set(pattern_ids)):
        errors.append("revision dossier.diagnostic_pattern_ids must be sorted and unique")
    elif not set(pattern_ids) <= set(projection_patterns):
        errors.append("revision dossier.diagnostic_pattern_ids contains patterns absent from the diagnostic projection")
    declared = set(pattern_ids) if isinstance(pattern_ids, list) else set()
    evidences = dossier.get("training_evidence")
    evidence_map: dict[str, dict[str, Any]] = {}
    replay_cache: dict[str, dict[str, Any]] = {}
    records = list(training_records)
    if not isinstance(evidences, list) or not evidences:
        errors.append("revision dossier.training_evidence must be a non-empty array")
        evidences = []
    for index, item in enumerate(evidences):
        prefix = f"training_evidence[{index}]"
        if not isinstance(item, dict) or set(item) != EVIDENCE_FIELDS: errors.append(f"{prefix} has an invalid exact field set"); continue
        evidence_id = item.get("evidence_id")
        if not isinstance(evidence_id, str) or not SAFE_ID.fullmatch(evidence_id): errors.append(f"{prefix}.evidence_id is unsafe")
        elif evidence_id in evidence_map: errors.append(f"{prefix}.evidence_id must be unique")
        else: evidence_map[evidence_id] = item
        member_ids = item.get("pattern_ids")
        if not isinstance(member_ids, list) or not member_ids or any(not isinstance(value, str) for value in member_ids):
            errors.append(f"{prefix}.pattern_ids must be a non-empty string array")
        elif member_ids != sorted(set(member_ids)):
            errors.append(f"{prefix}.pattern_ids must be sorted and unique")
        elif not set(member_ids) <= declared:
            errors.append(f"{prefix}.pattern_ids contains members outside diagnostic_pattern_ids")
        request_id = item.get("request_id")
        if not isinstance(request_id, str) or not SAFE_ID.fullmatch(request_id):
            errors.append(f"{prefix}.request_id is unsafe")
        else:
            matches = projection_requests.get(request_id, [])
            if len(matches) != 1:
                errors.append(f"{prefix}.request_id must resolve to exactly one diagnostic investigation request")
            elif matches[0].get("pattern_id") not in (member_ids if isinstance(member_ids, list) else []):
                errors.append(f"{prefix}.request pattern {matches[0]['pattern_id']!r} must be covered by this evidence pattern_ids")
        query = item.get("query")
        if not isinstance(query, dict):
            errors.append(f"{prefix}.query must be a Query v3 object")
        else:
            try: report = validate_request(query, capabilities)
            except (KeyError, TypeError, ValueError) as exc: report = {"valid": False, "errors": [str(exc)]}
            if not report.get("valid"): errors.append(f"{prefix}.query is not a legal Query v3 request: {'; '.join(report.get('errors', []))}")
            elif records:
                key = json.dumps(query, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                replayed = replay_cache.get(key)
                if replayed is None:
                    replayed = execute_query(records, query, capabilities, contract)
                    replay_cache[key] = replayed
                if item.get("result") != replayed:
                    errors.append(f"{prefix}.result differs from independent Query Engine replay on registered normalized Training")
    ordered = [item.get("evidence_id") for item in evidences if isinstance(item, dict)]
    if ordered != sorted(ordered): errors.append("revision dossier.training_evidence must be sorted by evidence_id")
    findings = dossier.get("no_publishable_revision_findings")
    seen_finding_patterns: set[str] = set()
    if isinstance(findings, list):
        for index, item in enumerate(findings):
            prefix = f"no_publishable_revision_findings[{index}]"
            if not isinstance(item, dict) or set(item) != NO_PUBLISHABLE_FINDING_FIELDS:
                errors.append(f"{prefix} must contain exactly {sorted(NO_PUBLISHABLE_FINDING_FIELDS)}")
                continue
            pattern_id = item.get("pattern_id")
            if not isinstance(pattern_id, str) or pattern_id not in declared:
                errors.append(f"{prefix}.pattern_id must reference diagnostic_pattern_ids")
            elif pattern_id in seen_finding_patterns:
                errors.append(f"{prefix}.pattern_id must be unique")
            else:
                seen_finding_patterns.add(pattern_id)
            refs = item.get("training_evidence_refs")
            if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or not ref for ref in refs) or refs != sorted(set(refs)):
                errors.append(f"{prefix}.training_evidence_refs must be a non-empty sorted unique string array")
                refs = []
            unknown = sorted(set(refs) - set(evidence_map))
            if unknown:
                errors.append(f"{prefix}.training_evidence_refs contains unknown evidence IDs: {unknown[:5]}")
            covered: set[str] = set()
            for evidence_id in refs:
                evidence = evidence_map.get(evidence_id)
                if isinstance(evidence, dict) and isinstance(evidence.get("pattern_ids"), list): covered.update(evidence["pattern_ids"])
            if isinstance(pattern_id, str) and pattern_id not in covered:
                errors.append(f"{prefix} is not covered by its Training evidence")
            if not isinstance(item.get("reason"), str) or not item["reason"].strip():
                errors.append(f"{prefix}.reason must be non-empty")
    return errors


def validate_no_publishable_revision_closure(dossier: Any, projection: Any) -> list[str]:
    """Require complete Training-backed closure before a zero-candidate round may finalize."""
    if not isinstance(dossier, dict) or not isinstance(projection, dict):
        return ["zero-candidate closure requires a valid revision dossier and diagnostic projection"]
    patterns = {item.get("pattern_id") for item in projection.get("patterns", []) if isinstance(item, dict) and isinstance(item.get("pattern_id"), str)}
    reliable_requests = [item for item in projection.get("training_investigation_requests", []) if isinstance(item, dict) and item.get("pattern_id") in patterns and isinstance(item.get("request_id"), str)]
    if not reliable_requests:
        return ["zero-candidate closure requires at least one reliable Training investigation request"]
    evidences = [item for item in dossier.get("training_evidence", []) if isinstance(item, dict)]
    evidence_request_ids = {item.get("request_id") for item in evidences if isinstance(item.get("request_id"), str)}
    required_request_ids = {item["request_id"] for item in reliable_requests}
    errors: list[str] = []
    missing_requests = sorted(required_request_ids - evidence_request_ids)
    if missing_requests:
        errors.append(f"zero-candidate closure is missing Training evidence for investigation requests: {missing_requests[:5]}")
    required_patterns = {item["pattern_id"] for item in reliable_requests}
    findings = dossier.get("no_publishable_revision_findings")
    finding_patterns = {item.get("pattern_id") for item in findings if isinstance(item, dict) and isinstance(item.get("pattern_id"), str)} if isinstance(findings, list) else set()
    missing_patterns = sorted(required_patterns - finding_patterns)
    if missing_patterns:
        errors.append(f"zero-candidate closure is missing no-publishable findings for trigger patterns: {missing_patterns[:5]}")
    extra_patterns = sorted(finding_patterns - required_patterns)
    if extra_patterns:
        errors.append(f"zero-candidate closure findings include non-trigger patterns: {extra_patterns[:5]}")
    return errors


def validate_candidate_lineage(candidate: dict[str, Any], *, dossier: dict[str, Any]) -> list[str]:
    """error_pattern_refs ⊆ diagnostic_pattern_ids; training_evidence_refs ⊆
    training_evidence ids; every referenced pattern covered by ≥1 referenced evidence."""
    errors: list[str] = []
    refs = candidate.get("error_pattern_refs"); evidence_refs = candidate.get("training_evidence_refs"); prefix = f"candidates[{candidate.get('revision_id', '?')}]"
    declared = dossier.get("diagnostic_pattern_ids") if isinstance(dossier, dict) else None
    evidences = dossier.get("training_evidence") if isinstance(dossier, dict) else None
    if isinstance(declared, list) and isinstance(refs, list) and not set(refs) <= set(declared):
        errors.append(f"{prefix}.error_pattern_refs contains patterns outside diagnostic_pattern_ids")
    evidence_map = {item.get("evidence_id"): item for item in evidences if isinstance(item, dict)} if isinstance(evidences, list) else {}
    if isinstance(evidence_refs, list) and not set(evidence_refs) <= set(evidence_map):
        errors.append(f"{prefix}.training_evidence_refs contains unknown evidence IDs")
    covered: set[str] = set()
    for evidence_id in evidence_refs if isinstance(evidence_refs, list) else []:
        item = evidence_map.get(evidence_id)
        if isinstance(item, dict) and isinstance(item.get("pattern_ids"), list): covered.update(item["pattern_ids"])
    if isinstance(refs, list) and not set(refs) <= covered:
        missing = sorted(set(refs) - covered)
        errors.append(f"{prefix} references patterns without Training evidence coverage: {missing[:5]}")
    return errors


def revision_slice_for_candidate(projection: dict[str, Any], dossier: dict[str, Any], candidate_item: dict[str, Any]) -> dict[str, Any]:
    """Build the deterministic referenced-only packet slice: exactly the cited
    patterns, diagnoses, requests and Training evidence, sorted by stable ID."""
    refs = candidate_item.get("error_pattern_refs") if isinstance(candidate_item, dict) else None
    evidence_refs = candidate_item.get("training_evidence_refs") if isinstance(candidate_item, dict) else None
    refs = refs if isinstance(refs, list) else []
    evidence_refs = evidence_refs if isinstance(evidence_refs, list) else []
    ref_set = set(refs)
    patterns = sorted(
        (deepcopy(item) for item in projection.get("patterns", []) if isinstance(item, dict) and item.get("pattern_id") in ref_set),
        key=lambda item: item["pattern_id"],
    )
    diagnoses = sorted(
        (deepcopy(item) for item in projection.get("diagnoses", []) if isinstance(item, dict) and item.get("pattern_id") in ref_set),
        key=lambda item: (item["pattern_id"], item.get("source_error_id", "")),
    )
    evidence_map = {item.get("evidence_id"): deepcopy(item) for item in dossier.get("training_evidence", []) if isinstance(item, dict)}
    cited = [evidence_map[eid] for eid in sorted(set(evidence_refs) & set(evidence_map))]
    request_ids = sorted({item["request_id"] for item in cited if isinstance(item.get("request_id"), str)})
    requests = sorted(
        (deepcopy(item) for item in projection.get("training_investigation_requests", []) if isinstance(item, dict) and item.get("request_id") in request_ids),
        key=lambda item: item["request_id"],
    )
    return {"schema_version": SLICE_SCHEMA, "patterns": patterns, "diagnoses": diagnoses, "requests": requests, "training_evidence": cited}
