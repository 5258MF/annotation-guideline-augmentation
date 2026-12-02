"""Deterministic Candidate-wise Audit packets, validation and reduction."""
from __future__ import annotations

import json
import math
import re
import uuid
from pathlib import Path
from typing import Any, Iterable

try:
    from .annotation_common import atomic_dump_json, make_report
    from .audited_scope import extract_audited_scope
    from .semantic_induction import SEMANTIC_RULE_FIELDS, validate_semantic_rule
except ImportError:  # pragma: no cover
    from annotation_common import atomic_dump_json, make_report
    from audited_scope import extract_audited_scope
    from semantic_induction import SEMANTIC_RULE_FIELDS, validate_semantic_rule

FORMAL_AUDIT_SCHEMA = "creator-formal-rule-audit-v2"
VERDICT_SCHEMA = "creator-semantic-verdict-v2"
INVOCATION_SCHEMA = "creator-auditor-invocation-v1"
PACKET_SCHEMA = "creator-audit-packet-v1"
SAFE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
INITIAL_DECISIONS = {"accepted", "accepted_with_scope", "rejected", "needs_review"}
RETIRE_DECISIONS = {"retain", "retire"}
SUBJECT_TYPES = {"initial_rule", "revision_add", "revision_replace", "revision_retire"}
RULE_FIELDS = {*SEMANTIC_RULE_FIELDS, "scope"}
GENERALIZATION_FIELDS = {"status", "failure_modes", "rationale"}
GENERALIZATION_STATUSES = {"generalizable", "not_generalizable"}
VERDICT_FIELDS = {"schema_version", "invocation_id", "packet_id", "subject_type", "subject_id", "decision", "rationale", "generalization_assessment", "published_rule"}
TRACE_FIELDS = {"sample_id", "supporting_observations", "conflicting_observations"}
PACKET_FILES = {"input_manifest.json", "candidate.json", "dossier_slice.json", "TASK.md"}
EXECUTION_FILES = {"auditor_invocation.json"}
OUTPUT_FILES = {"semantic_verdict.json", "sample_decisions.jsonl"}
RECEIPT_NAME = "auditor_invocation.json"


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def derive_classification(supporting_observations: Any, conflicting_observations: Any) -> str:
    if isinstance(conflicting_observations, list) and conflicting_observations:
        return "counterexample"
    if isinstance(supporting_observations, list) and supporting_observations:
        return "support"
    return "out_of_scope"


def deterministic_packet_id(iteration: int, subject_type: str, subject_id: str) -> str:
    if not isinstance(iteration, int) or isinstance(iteration, bool) or iteration not in {0, 1, 2}:
        raise ValueError("iteration must be 0, 1 or 2")
    if subject_type not in SUBJECT_TYPES or not isinstance(subject_id, str) or not SAFE_ID.fullmatch(subject_id):
        raise ValueError("unsafe audit subject identity")
    return f"audit-packet-v{iteration}-{subject_type}-{subject_id}"


def _task_text(subject_type: str) -> str:
    subject = "the current published rule" if subject_type == "revision_retire" else "the supplied candidate"
    return (
        "# Candidate-specific audit\n\n"
        f"Audit only {subject}. Inspect every Training sample and write exactly one final decision row per sample.\n"
        "Use only replayable analysis_unit or /input/... observations. Do not inspect Validation or other candidates.\n"
    )


def build_packet_files(*, candidate: dict[str, Any], dossier_slice: dict[str, Any], training_sample_ids: list[str], iteration: int, subject_type: str, subject_id: str) -> dict[str, bytes]:
    packet_id = deterministic_packet_id(iteration, subject_type, subject_id)
    manifest = {
        "schema_version": PACKET_SCHEMA, "packet_id": packet_id, "subject_type": subject_type,
        "subject_id": subject_id, "iteration": iteration, "training_sample_ids": list(training_sample_ids),
        "candidate_file": "candidate.json", "dossier_slice_file": "dossier_slice.json", "task_file": "TASK.md",
    }
    return {
        "input_manifest.json": _canonical_json(manifest).encode("utf-8"),
        "candidate.json": _canonical_json(candidate).encode("utf-8"),
        "dossier_slice.json": _canonical_json(dossier_slice).encode("utf-8"),
        "TASK.md": _task_text(subject_type).encode("utf-8"),
    }


def dossier_slice_for_candidate(dossier: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    by_id: dict[str, dict[str, Any]] = {}
    for field, values in dossier.items():
        if field == "schema_version" or not isinstance(values, list): continue
        for item in values:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                if item["id"] in by_id: raise ValueError("duplicate dossier evidence ID")
                by_id[item["id"]] = {"section": field, "item": item}
    refs = candidate.get("dossier_refs")
    if not isinstance(refs, list) or any(ref not in by_id for ref in refs): raise ValueError("candidate contains unknown dossier reference")
    return {"schema_version": "creator-audit-dossier-slice-v1", "items": [by_id[ref] for ref in refs]}


def write_audit_packet(packet_root: Path, *, candidate: dict[str, Any], dossier_slice: dict[str, Any], training_sample_ids: list[str], iteration: int, subject_type: str, subject_id: str) -> Path:
    root = Path(packet_root)
    if root.exists(): raise ValueError("audit packet directory already exists")
    input_dir = root / "input"; input_dir.mkdir(parents=True)
    for name, payload in build_packet_files(candidate=candidate, dossier_slice=dossier_slice, training_sample_ids=training_sample_ids, iteration=iteration, subject_type=subject_type, subject_id=subject_id).items():
        (input_dir / name).write_bytes(payload)
    (root / "execution").mkdir(); (root / "output").mkdir()
    return root


def verify_packet_input(packet_root: Path, *, candidate: dict[str, Any], dossier_slice: dict[str, Any], training_sample_ids: list[str], iteration: int, subject_type: str, subject_id: str) -> list[str]:
    errors: list[str] = []; root = Path(packet_root); input_dir = root / "input"
    candidates = [root, input_dir]
    if input_dir.is_dir(): candidates.extend(input_dir.rglob("*"))
    for path in candidates:
        if path.is_symlink(): errors.append(f"audit packet contains symlink: {path.name}")
    actual = {item.name for item in input_dir.iterdir()} if input_dir.is_dir() else set()
    if actual != PACKET_FILES:
        return errors + [f"audit packet input file set must be {sorted(PACKET_FILES)}"]
    expected = build_packet_files(candidate=candidate, dossier_slice=dossier_slice, training_sample_ids=training_sample_ids, iteration=iteration, subject_type=subject_type, subject_id=subject_id)
    for name, payload in expected.items():
        if (input_dir / name).read_bytes() != payload: errors.append(f"audit packet input differs from deterministic regeneration: {name}")
    return errors


def verify_packet_collection(packet_root: Path) -> list[str]:
    errors: list[str] = []; root = Path(packet_root)
    if root.is_symlink(): errors.append(f"audit packet contains symlink: {root.name}")
    for sub, expected in (("execution", EXECUTION_FILES), ("output", OUTPUT_FILES)):
        directory = root / sub
        if directory.is_symlink(): errors.append(f"audit packet contains symlink: {directory.name}"); continue
        actual = {item.name for item in directory.iterdir()} if directory.is_dir() else None
        if actual is None: errors.append(f"audit packet {sub}/ directory is missing"); continue
        for item in directory.iterdir():
            if item.is_symlink(): errors.append(f"audit packet contains symlink: {sub}/{item.name}")
        if actual != expected: errors.append(f"audit packet {sub}/ file set must be {sorted(expected)}")
    return errors


INVOCATION_ID_PATTERN = re.compile(r"^invocation-[0-9a-f]{32}$")


def _registered_invocation_rows(root: Path, registry: dict[str, Any]) -> list[tuple[str, Any, str, Any, str]]:
    """Fail-closed history rows: (artifact_id, iteration, kind, subject_key, invocation_id)."""
    try:
        from .artifact_registry import find_by_type
    except ImportError:  # pragma: no cover
        from artifact_registry import find_by_type
    rows: list[tuple[str, Any, str, Any, str]] = []
    for kind, list_key in (("rule_audit", "rules"), ("revision_audit", "revisions")):
        for entry in find_by_type(registry, {kind}):
            artifact_id = entry.get("artifact_id")
            try:
                value = json.loads((root / entry["path"]).read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError, KeyError) as exc:
                raise ValueError(f"registered {kind} artifact {artifact_id} is unreadable: {exc}") from exc
            expected_schema = FORMAL_AUDIT_SCHEMA if kind == "rule_audit" else "creator-formal-revision-audit-v2"
            if not isinstance(value, dict) or value.get("schema_version") != expected_schema:
                raise ValueError(f"registered {kind} artifact {artifact_id} has an invalid schema")
            if value.get("iteration") != entry.get("iteration"):
                raise ValueError(f"registered {kind} artifact {artifact_id} iteration does not match the Registry producer iteration")
            items = value.get(list_key)
            if not isinstance(items, list): raise ValueError(f"registered {kind} artifact {artifact_id} is missing its {list_key} array")
            for item in items:
                if not isinstance(item, dict): raise ValueError(f"registered {kind} artifact {artifact_id} contains a malformed {list_key} row")
                invocation = item.get("invocation_id")
                subject_key = item.get("revision_id", item.get("rule_id"))
                if not isinstance(invocation, str) or not INVOCATION_ID_PATTERN.fullmatch(invocation):
                    raise ValueError(f"registered {kind} artifact {artifact_id} contains a malformed invocation_id")
                rows.append((str(artifact_id), entry.get("iteration"), kind, subject_key, invocation))
    counts: dict[str, int] = {}
    for row in rows: counts[row[4]] = counts.get(row[4], 0) + 1
    duplicates = sorted(invocation for invocation, count in counts.items() if count > 1)
    if duplicates: raise ValueError(f"duplicate invocation ids inside the registered audit history: {duplicates[:3]}")
    return rows


def collect_known_invocation_ids(workspace: Path, registry: dict[str, Any]) -> set[str]:
    """Historical invocation authority: every invocation_id inside registered rule_audit.rules / revision_audit.revisions (fail closed)."""
    root = Path(workspace)
    return {row[4] for row in _registered_invocation_rows(root, registry)}


def assert_build_wide_invocation_uniqueness(packet_roots: Iterable[Path], known_ids: set[str]) -> list[str]:
    errors: list[str] = []; seen: dict[str, str] = {}
    for packet in packet_roots:
        target = Path(packet) / "execution" / RECEIPT_NAME
        try:
            receipt = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        invocation = receipt.get("invocation_id") if isinstance(receipt, dict) else None
        if not isinstance(invocation, str): continue
        if invocation in known_ids:
            errors.append(f"invocation_id was already used by a previously registered audit or active receipt: {invocation}")
        if invocation in seen:
            errors.append(f"invocation_id is reused across audit packets ({seen[invocation]}): {invocation}")
        seen[invocation] = Path(packet).name
    return errors


def create_invocation_receipt(packet_root: Path) -> dict[str, Any]:
    root = Path(packet_root); manifest = json.loads((root / "input" / "input_manifest.json").read_text(encoding="utf-8")); target = root / "execution" / "auditor_invocation.json"
    if target.exists(): raise ValueError("auditor invocation receipt already exists")
    receipt = {"schema_version": INVOCATION_SCHEMA, "invocation_id": f"invocation-{uuid.uuid4().hex}", "packet_id": manifest["packet_id"], "subject_type": manifest["subject_type"], "subject_id": manifest["subject_id"], "iteration": manifest["iteration"]}
    atomic_dump_json(target, receipt); return receipt


def validate_invocation_receipt(value: Any, manifest: dict[str, Any]) -> list[str]:
    exact = {"schema_version", "invocation_id", "packet_id", "subject_type", "subject_id", "iteration"}
    if not isinstance(value, dict) or set(value) != exact: return ["auditor invocation receipt has an invalid exact field set"]
    errors: list[str] = []
    if value.get("schema_version") != INVOCATION_SCHEMA: errors.append(f"invocation schema_version must be {INVOCATION_SCHEMA}")
    if not isinstance(value.get("invocation_id"), str) or not re.fullmatch(r"invocation-[0-9a-f]{32}", value["invocation_id"]): errors.append("invocation_id is invalid")
    for field in ("packet_id", "subject_type", "subject_id", "iteration"):
        if value.get(field) != manifest.get(field): errors.append(f"invocation {field} does not match packet")
    return errors


def _validate_published_rule(rule: Any, *, decision: str, task_contract: dict[str, Any]) -> list[str]:
    if not isinstance(rule, dict) or set(rule) != RULE_FIELDS: return ["published_rule has an invalid exact field set"]
    errors = validate_semantic_rule(rule, prefix="published_rule", targets=set(task_contract.get("targets", [])), exact_fields=RULE_FIELDS)
    if decision == "accepted" and rule.get("scope") is not None: errors.append("accepted rule scope must be null")
    if decision == "accepted_with_scope":
        try: extract_audited_scope(rule, task_contract)
        except ValueError as exc: errors.append(str(exc))
    return errors


def validate_generalization_assessment(value: Any, *, subject_type: str) -> list[str]:
    if subject_type == "revision_retire":
        return [] if value is None else ["revision_retire generalization_assessment must be null"]
    if not isinstance(value, dict) or set(value) != GENERALIZATION_FIELDS:
        return ["generalization_assessment has an invalid exact field set"]
    errors: list[str] = []
    status = value.get("status")
    if status not in GENERALIZATION_STATUSES:
        errors.append("generalization_assessment.status is invalid")
    modes = value.get("failure_modes")
    if not isinstance(modes, list) or modes != sorted(set(modes)) or any(not isinstance(mode, str) or not SAFE_ID.fullmatch(mode) for mode in modes):
        errors.append("generalization_assessment.failure_modes must be sorted unique safe IDs")
    elif status == "generalizable" and modes:
        errors.append("generalizable assessment must have no failure modes")
    elif status == "not_generalizable" and not modes:
        errors.append("not_generalizable assessment requires at least one failure mode")
    if not isinstance(value.get("rationale"), str) or not value["rationale"].strip():
        errors.append("generalization_assessment.rationale must be non-empty")
    return errors


def validate_semantic_verdict(value: Any, receipt: dict[str, Any], task_contract: dict[str, Any]) -> list[str]:
    if not isinstance(value, dict) or set(value) != VERDICT_FIELDS: return ["semantic verdict has an invalid exact field set"]
    errors: list[str] = []
    if value.get("schema_version") != VERDICT_SCHEMA: errors.append(f"semantic verdict schema_version must be {VERDICT_SCHEMA}")
    for field in ("invocation_id", "packet_id", "subject_type", "subject_id"):
        if value.get(field) != receipt.get(field): errors.append(f"semantic verdict {field} does not match invocation")
    subject_type, decision = value.get("subject_type"), value.get("decision"); allowed = RETIRE_DECISIONS if subject_type == "revision_retire" else INITIAL_DECISIONS
    if decision not in allowed: errors.append("semantic verdict decision is invalid for subject_type")
    if not isinstance(value.get("rationale"), str) or not value["rationale"].strip(): errors.append("semantic verdict rationale must be non-empty")
    errors.extend(validate_generalization_assessment(value.get("generalization_assessment"), subject_type=subject_type))
    publishable = subject_type != "revision_retire" and decision in {"accepted", "accepted_with_scope"}
    if publishable: errors.extend(_validate_published_rule(value.get("published_rule"), decision=decision, task_contract=task_contract))
    elif value.get("published_rule") is not None: errors.append("non-publishable semantic verdict must have published_rule=null")
    return errors


def _observation_valid(observation: Any, sample_id: str, record: dict[str, Any]) -> bool:
    if not isinstance(observation, dict) or set(observation) != {"source", "reference"} or observation.get("source") not in {"analysis_unit", "input_observation"}: return False
    ref = observation.get("reference")
    if not isinstance(ref, dict) or ref.get("sample_id") != sample_id: return False
    if observation["source"] == "analysis_unit":
        if set(ref) != {"sample_id", "unit_index"}: return False
        index = ref.get("unit_index"); return isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(record.get("analysis_units", []))
    if set(ref) - {"sample_id", "field_path", "value", "occurrence"} or not {"sample_id", "field_path", "value"} <= set(ref): return False
    pointer = ref.get("field_path")
    if not isinstance(pointer, str) or not pointer.startswith("/input/"): return False
    try:
        from .task_contract import resolve_pointer
    except ImportError:  # pragma: no cover
        from task_contract import resolve_pointer
    try: actual = resolve_pointer(record, pointer)
    except (KeyError, IndexError, ValueError): return False
    if actual != ref.get("value"): return False
    if isinstance(actual, str):
        occurrence = ref.get("occurrence"); return isinstance(occurrence, int) and not isinstance(occurrence, bool) and occurrence >= 0
    return "occurrence" not in ref


def validate_sample_decisions(rows: Any, training_records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    ordered = [row for row in training_records if isinstance(row, dict)]; records = {row.get("sample_id"): row for row in ordered if isinstance(row.get("sample_id"), str)}; errors: list[str] = []
    if len(records) != len(ordered): errors.append("Training sample IDs must be unique non-empty strings")
    if not isinstance(rows, list): return {**make_report(errors + ["sample_decisions must be an array"], []), "counts": {}, "training_count": len(records)}
    seen: set[str] = set(); counts = {"support": 0, "counterexample": 0, "out_of_scope": 0}; submitted_order: list[str] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != TRACE_FIELDS: errors.append(f"sample_decisions[{index}] has an invalid exact field set"); continue
        sample_id = row.get("sample_id"); submitted_order.append(sample_id)
        if sample_id not in records: errors.append(f"sample_decisions[{index}] references unknown sample_id"); continue
        if sample_id in seen: errors.append(f"duplicate sample decision: {sample_id}")
        seen.add(sample_id); supporting, conflicting = row.get("supporting_observations"), row.get("conflicting_observations")
        if not isinstance(supporting, list) or not isinstance(conflicting, list): errors.append(f"sample_decisions[{index}] observation arrays are required"); continue
        if any(not _observation_valid(obs, sample_id, records[sample_id]) for obs in [*supporting, *conflicting]): errors.append(f"sample_decisions[{index}] contains an invalid observation")
        derived = derive_classification(supporting, conflicting)
        counts[derived] += 1
    expected_order = [row["sample_id"] for row in ordered]
    if submitted_order != expected_order: errors.append("sample_decisions must follow exact Training order")
    missing = sorted(set(records) - seen)
    if missing: errors.append(f"sample_decisions is missing Training IDs: {missing[:5]}")
    return {**make_report(errors, []), "counts": counts, "training_count": len(records)}


def _load_packet(packet_root: Path) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    root = Path(packet_root); manifest = json.loads((root / "input" / "input_manifest.json").read_text(encoding="utf-8")); receipt = json.loads((root / "execution" / "auditor_invocation.json").read_text(encoding="utf-8")); verdict = json.loads((root / "output" / "semantic_verdict.json").read_text(encoding="utf-8")); rows = [json.loads(line) for line in (root / "output" / "sample_decisions.jsonl").read_text(encoding="utf-8").splitlines() if line]
    errors = validate_invocation_receipt(receipt, manifest)
    if errors: raise ValueError("invalid invocation receipt: " + "; ".join(errors))
    return receipt, verdict, rows


def reduce_audit_packet(packet_root: Path, training_records: Iterable[dict[str, Any]], task_contract: dict[str, Any]) -> dict[str, Any]:
    collection_errors = verify_packet_collection(packet_root)
    if collection_errors: raise ValueError("invalid audit packet layout: " + "; ".join(collection_errors))
    records = list(training_records); receipt, verdict, rows = _load_packet(packet_root); errors = validate_semantic_verdict(verdict, receipt, task_contract); trace = validate_sample_decisions(rows, records); errors.extend(trace["errors"])
    if errors: raise ValueError("invalid audit packet output: " + "; ".join(errors))
    counts = trace["counts"]; denominator = counts["support"] + counts["counterexample"]; precision = round(counts["support"] / denominator, 12) if denominator else None; minimum_support = min(5, max(2, math.ceil(len(records) / 20))); decision = verdict["decision"]
    generalization = verdict.get("generalization_assessment") if isinstance(verdict.get("generalization_assessment"), dict) else {}
    generalizable = generalization.get("status") == "generalizable"
    admitted = decision in {"accepted", "accepted_with_scope"} and generalizable and precision is not None and precision >= 0.90 and counts["support"] >= minimum_support
    admission_errors: list[str] = []
    if decision in {"accepted", "accepted_with_scope"} and counts["support"] < minimum_support: admission_errors.append("minimum_support_not_met")
    if decision in {"accepted", "accepted_with_scope"} and (precision is None or precision < 0.90): admission_errors.append("minimum_precision_not_met")
    if decision in {"accepted", "accepted_with_scope"} and not generalizable: admission_errors.append("generalization_not_met")
    formal_status = decision if admitted or decision in {"rejected", "needs_review"} else "needs_review"; published = verdict["published_rule"]
    candidate_source = json.loads((Path(packet_root) / "input" / "candidate.json").read_text(encoding="utf-8"))
    if isinstance(published, dict) and (published.get("rule_id") != candidate_source.get("rule_id") or published.get("rule_version") != 1):
        raise ValueError("initial published rule must preserve the Candidate rule_id with rule_version=1")
    source = published if isinstance(published, dict) else candidate_source
    classified = [(row["sample_id"], derive_classification(row["supporting_observations"], row["conflicting_observations"])) for row in rows]
    semantic = {field: source.get(field) for field in SEMANTIC_RULE_FIELDS}
    return {**semantic, "scope": source.get("scope"), "generalization_assessment": generalization, "auditor_decision": decision, "formal_status": formal_status, "support_count": counts["support"], "counterexample_count": counts["counterexample"], "out_of_scope_count": counts["out_of_scope"], "empirical_precision": precision, "support_sample_ids": [sample_id for sample_id, classification in classified if classification == "support"], "counterexample_sample_ids": [sample_id for sample_id, classification in classified if classification == "counterexample"], "out_of_scope_sample_ids": [sample_id for sample_id, classification in classified if classification == "out_of_scope"], "invocation_id": receipt["invocation_id"], "admission_errors": admission_errors}


def reduce_audit_packets(packet_dirs: Iterable[Path], training_records: Iterable[dict[str, Any]], task_contract: dict[str, Any], *, iteration: int) -> dict[str, Any]:
    records = list(training_records); rules = [reduce_audit_packet(path, records, task_contract) for path in sorted(packet_dirs, key=lambda item: item.name)]; rules.sort(key=lambda item: item["rule_id"])
    if len({rule["rule_id"] for rule in rules}) != len(rules): raise ValueError("duplicate rule_id in audit packets")
    return {"schema_version": FORMAL_AUDIT_SCHEMA, "iteration": iteration, "training_record_count": len(records), "audit_policy": {"minimum_empirical_precision": 0.90, "minimum_support": "min(5,max(2,ceil(training_record_count/20)))", "out_of_scope_in_denominator": False, "generalization_required": True}, "rules": rules}
