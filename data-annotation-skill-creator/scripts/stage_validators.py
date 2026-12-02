"""Independent fixed admission gates for every Creator v4 stage."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

try:
    from .annotation_common import load_json, make_report, resolve_relative_path
    from .artifact_registry import validate_registry
    from .audit_reducer import assert_build_wide_invocation_uniqueness, collect_known_invocation_ids, dossier_slice_for_candidate, reduce_audit_packets, verify_packet_collection, verify_packet_input
    from .build_annotation_skill import build_annotation_skill, snapshot_tree
    from .build_state import REQUIRED_ARTIFACT_KINDS, TRANSITIONS, validate_state
    from .audit_delegation_authority import (
        fanout_regeneration_rows as _fanout_rows,
        load_and_validate_fanout,
        resolve_audit_context,
        verify_child_handoff_exact,
    )
    from .error_report import has_reliable_revision_trigger, project_revision_handoff, validate_error_report
    from .evaluator_harness import run_plugin_evaluation_from_unified
    from .execution_receipt import validate_execution_receipt
    from .finalize_build import validate_staged_finalize
    from .formal_audit_authority import resolve_current_formal_audit
    from .mechanical_setup import run_setup
    from .revision_reducer import apply_revision_delta, reduce_revision_packets, validate_revision_candidates
    from .revision_dossier import revision_slice_for_candidate, validate_candidate_lineage, validate_no_publishable_revision_closure, validate_revision_dossier
    from .semantic_induction import validate_induction_dossier, validate_rule_candidates
    from .semantic_handoff import build_expected_semantic_handoff, verify_semantic_handoff_exact
    from .subagent_delegation import ORDINARY_STAGE_ROLES
    from .validation_sharding import validate_collected_outputs, validation_terminal_status
except ImportError:  # pragma: no cover
    from annotation_common import load_json, make_report, resolve_relative_path
    from artifact_registry import validate_registry
    from audit_reducer import assert_build_wide_invocation_uniqueness, collect_known_invocation_ids, dossier_slice_for_candidate, reduce_audit_packets, verify_packet_collection, verify_packet_input
    from build_annotation_skill import build_annotation_skill, snapshot_tree
    from build_state import REQUIRED_ARTIFACT_KINDS, TRANSITIONS, validate_state
    from audit_delegation_authority import (
        fanout_regeneration_rows as _fanout_rows,
        load_and_validate_fanout as _load_fanout_manifest,
        resolve_audit_context,
        verify_child_handoff_exact,
    )
    from error_report import has_reliable_revision_trigger, project_revision_handoff, validate_error_report
    from evaluator_harness import run_plugin_evaluation_from_unified
    from execution_receipt import validate_execution_receipt
    from finalize_build import validate_staged_finalize
    from formal_audit_authority import resolve_current_formal_audit
    from mechanical_setup import run_setup
    from revision_reducer import apply_revision_delta, reduce_revision_packets, validate_revision_candidates
    from revision_dossier import revision_slice_for_candidate, validate_candidate_lineage, validate_no_publishable_revision_closure, validate_revision_dossier
    from semantic_induction import validate_induction_dossier, validate_rule_candidates
    from semantic_handoff import build_expected_semantic_handoff, verify_semantic_handoff_exact
    from subagent_delegation import ORDINARY_STAGE_ROLES
    from validation_sharding import validate_collected_outputs, validation_terminal_status


def _entries(registry: dict[str, Any]) -> dict[str, dict[str, Any]]: return {item.get("artifact_id"): item for item in registry.get("artifacts", []) if isinstance(item, dict)}


def _registered(root: Path, state: dict[str, Any], registry: dict[str, Any], kind: str, errors: list[str], *, directory: bool = False) -> Path | None:
    entry = _entries(registry).get(state.get("artifacts", {}).get(kind))
    if not isinstance(entry, dict): errors.append(f"registered {kind} is required"); return None
    try:
        path = resolve_relative_path(root, entry.get("path"), must_exist=True)
        if path.is_symlink() or (directory and not path.is_dir()) or (not directory and not path.is_file()): raise ValueError("wrong regular-file/directory type")
        return path
    except (OSError, TypeError, ValueError) as exc: errors.append(f"registered {kind} path is invalid: {exc}"); return None


def _submitted(root: Path, result: dict[str, Any], errors: list[str]) -> dict[str, Path]:
    paths: dict[str, Path] = {}
    for item in result.get("artifacts", []):
        if not isinstance(item, dict): continue
        kind = item.get("kind")
        if not isinstance(kind, str): continue
        try:
            path = resolve_relative_path(root, item.get("path"), must_exist=True)
            if path.is_symlink(): raise ValueError("symlink is not allowed")
            paths[kind] = path
        except (OSError, TypeError, ValueError) as exc: errors.append(f"submitted {kind} path is invalid: {exc}")
    return paths


def _json(path: Path | None, label: str, errors: list[str]) -> Any:
    if path is None: return None
    try: return load_json(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc: errors.append(f"{label} is invalid JSON: {exc}"); return None


def _jsonl(path: Path | None, label: str, errors: list[str]) -> list[dict[str, Any]]:
    if path is None: return []
    rows: list[dict[str, Any]] = []
    try:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line: raise ValueError(f"blank line {number}")
            value = json.loads(line)
            if not isinstance(value, dict): raise ValueError(f"line {number} must be an object")
            rows.append(value)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc: errors.append(f"{label} is invalid JSONL: {exc}")
    return rows


def _validation_source(root: Path, state: dict[str, Any], registry: dict[str, Any], errors: list[str]) -> Path | None:
    registration_path = _registered(root, state, registry, "dataset_registration", errors)
    registration = _json(registration_path, "dataset_registration", errors)
    try:
        value = registration["partitions"]["validation"]["path"]; supplied = Path(value)
        if not supplied.is_absolute() or supplied.is_symlink() or not supplied.is_file(): raise ValueError("must be an absolute non-symlink regular file")
        return supplied.resolve(strict=True)
    except (KeyError, TypeError, OSError, ValueError) as exc: errors.append(f"registered Validation path is invalid: {exc}"); return None


def _load_fanout_manifest(root: Path, state: dict[str, Any], stage: str) -> tuple:
    """Thin wrapper calling the shared authority with a resolved AuditContext."""
    ctx = resolve_audit_context(root, state, stage)
    return load_and_validate_fanout(root, state, {}, ctx)


def _verify_fanout_boundary(root: Path, state: dict[str, Any], registry: dict[str, Any], stage: str) -> list[str]:
    """Stage-Gate boundary: exact manifest + exact child handoffs for every subject."""
    try:
        ctx, manifest_subjects = load_and_validate_fanout(root, state, {}, resolve_audit_context(root, state, stage))
        rows = _fanout_rows(ctx, root, state, registry)
    except ValueError as exc:
        return [f"audit fan-out boundary: {exc}"]
    shard_map = {item["shard_relative_path"]: item for item in manifest_subjects}
    if {row["subject_id"] for row in rows} != {item["subject_id"] for item in manifest_subjects}:
        return ["audit fan-out boundary: fanout_manifest.json subject set differs from deterministic regeneration"]
    errors: list[str] = []
    for row in rows:
        declared = shard_map.get(row["shard_relative_path"], {}).get("child_handoff_relative_path")
        errors.extend(verify_child_handoff_exact(root, state, registry, ctx, row, declared_relative=declared))
    return errors


def _project_error_report(root: Path, state: dict[str, Any], registry: dict[str, Any], errors: list[str]) -> dict[str, Any] | None:
    """Single projection authority: registered Error Report -> abstract Revision projection (never raises through validation)."""
    raw = _json(_registered(root, state, registry, "error_report", errors), "Error Report", errors)
    if not isinstance(raw, dict):
        return None
    try:
        return project_revision_handoff(raw)
    except (ValueError, KeyError, TypeError) as exc:
        errors.append(f"Error Report projection: {exc}")
        return None


def _audit_gate(root: Path, state: dict[str, Any], registry: dict[str, Any], submitted: dict[str, Path], errors: list[str], result: dict[str, Any]) -> dict[str, Any]:
    contract = _json(_registered(root, state, registry, "dataset_task_contract", errors), "Task Contract", errors); dossier = _json(_registered(root, state, registry, "induction_dossier", errors), "induction dossier", errors); candidates = _json(_registered(root, state, registry, "rule_candidates", errors), "rule candidates", errors); training = _jsonl(_registered(root, state, registry, "normalized_training", errors), "normalized Training", errors)
    audit = _json(submitted.get("rule_audit"), "Formal Audit", errors)
    if not all(isinstance(value, dict) for value in (contract, dossier, candidates, audit)): return {}
    candidate_report = validate_rule_candidates(candidates, targets=set(contract.get("targets", [])), dossier=dossier); errors.extend(candidate_report["errors"])
    try:
        ctx = resolve_audit_context(root, state, "rule_audit")
    except ValueError as exc:
        errors.append(f"AuditContext: {exc}"); return {}
    packet_base = ctx.packet_base
    expected_ids = [rule["rule_id"] for rule in candidates.get("rules", []) if isinstance(rule, dict)]
    actual_ids = sorted(path.name for path in packet_base.iterdir() if path.is_dir()) if packet_base.is_dir() else []
    if actual_ids != expected_ids: errors.append("Audit packet directory set does not match Candidate IDs"); return {}
    sample_ids = [row["sample_id"] for row in training]
    packets = [packet_base / rule_id for rule_id in expected_ids]
    for candidate in candidates["rules"]:
        slice_value = dossier_slice_for_candidate(dossier, candidate)
        errors.extend(verify_packet_input(packet_base / candidate["rule_id"], candidate=candidate, dossier_slice=slice_value, training_sample_ids=sample_ids, iteration=ctx.attempt_iteration, subject_type="initial_rule", subject_id=candidate["rule_id"]))
    for packet in packets: errors.extend(verify_packet_collection(packet))
    if not errors: errors.extend(assert_build_wide_invocation_uniqueness(packets, collect_known_invocation_ids(root, registry)))
    errors.extend(_verify_fanout_boundary(root, state, registry, "rule_audit"))
    if errors: return {}
    expected = reduce_audit_packets([packet_base / rule_id for rule_id in expected_ids], training, contract, iteration=ctx.base_iteration)
    if audit != expected: errors.append("submitted Formal Audit differs from canonical reducer output")
    publishable = sum(1 for rule in expected.get("rules", []) if isinstance(rule, dict) and rule.get("formal_status") in {"accepted", "accepted_with_scope"})
    if result.get("status") == "blocked":
        if publishable: errors.append("a Formal Audit with publishable rules cannot block; it must proceed to skill_assembly")
    elif not publishable:
        errors.append("a Formal Audit without publishable rules must be submitted as blocked")
    return {"publishable_rule_count": publishable}


def _revision_gate(root: Path, state: dict[str, Any], registry: dict[str, Any], submitted: dict[str, Path], errors: list[str], result: dict[str, Any]) -> dict[str, Any]:
    if result.get("status") != "completed":
        errors.append("Revision Audit cannot submit a blocked Stage Result; infrastructure failures abort the build and semantic outcomes are completed")
        return {}
    contract = _json(_registered(root, state, registry, "dataset_task_contract", errors), "Task Contract", errors); training = _jsonl(_registered(root, state, registry, "normalized_training", errors), "normalized Training", errors)
    try: previous, _, _ = resolve_current_formal_audit(root, state=state, registry=registry)
    except ValueError as exc: previous = None; errors.append(f"previous Formal Audit authority: {exc}")
    dossier = _json(_registered(root, state, registry, "revision_dossier", errors), "revision dossier", errors); projection = _project_error_report(root, state, registry, errors)
    candidates = _json(_registered(root, state, registry, "revision_candidates", errors), "revision candidates", errors); formal_revision = _json(submitted.get("revision_audit"), "Formal Revision Audit", errors); revised = _json(submitted.get("revised_rule_audit"), "revised Formal Audit", errors) if submitted.get("revised_rule_audit") is not None else None
    if not all(isinstance(value, dict) for value in (contract, previous, dossier, projection, candidates, formal_revision)): return {}
    try:
        ctx = resolve_audit_context(root, state, "revision_audit")
    except ValueError as exc:
        errors.append(f"AuditContext: {exc}"); return {}
    iteration = ctx.attempt_iteration; packet_base = ctx.packet_base; packet_map: dict[str, Path] = {}; previous_rules = {rule["rule_id"]: rule for rule in previous.get("rules", [])}
    for item in candidates.get("candidates", []):
        revision_id = item.get("revision_id"); packet = packet_base / revision_id; packet_map[revision_id] = packet
        subject = previous_rules.get(item.get("source_rule_id")) if item.get("action") == "retire" else item.get("candidate")
        slice_value = revision_slice_for_candidate(projection, dossier, item)
        errors.extend(verify_packet_input(packet, candidate=subject, dossier_slice=slice_value, training_sample_ids=[row["sample_id"] for row in training], iteration=iteration, subject_type=f"revision_{item.get('action')}", subject_id=revision_id))
    for packet in packet_map.values(): errors.extend(verify_packet_collection(packet))
    actual_ids = sorted(path.name for path in packet_base.iterdir() if path.is_dir()) if packet_base.is_dir() else []
    if actual_ids != sorted(packet_map): errors.append("Revision Audit packet directory set does not match Revision Candidate IDs")
    if not errors: errors.extend(assert_build_wide_invocation_uniqueness(list(packet_map.values()), collect_known_invocation_ids(root, registry)))
    errors.extend(_verify_fanout_boundary(root, state, registry, "revision_audit"))
    if errors: return {}
    expected_revision = reduce_revision_packets(packet_map, training, contract, previous, candidates, iteration=iteration)
    if formal_revision != expected_revision: errors.append("submitted Formal Revision Audit differs from canonical reducer output")
    admitted_count = sum(1 for row in expected_revision.get("revisions", []) if isinstance(row, dict) and row.get("admitted") is True)
    exact_set = {"revision_audit", "revised_rule_audit"} if admitted_count else {"revision_audit"}
    if set(submitted) != exact_set: errors.append(f"Revision Audit submission must contain exactly {sorted(exact_set)} for this admission outcome")
    if admitted_count and result.get("next_stage") != "skill_assembly": errors.append("an admitted Revision Audit must advance to skill_assembly")
    if not admitted_count and result.get("next_stage") != "finalize": errors.append("a zero-admission Revision Audit must advance to finalize")
    expected_revised = apply_revision_delta(previous, expected_revision)
    if admitted_count:
        if revised is None or revised != expected_revised: errors.append("submitted revised Formal Audit differs from canonical revision application")
    return {"admitted_delta_count": admitted_count, "artifact_producer_iteration": iteration}


def validate_stage_submission(root: Path, state: dict[str, Any], result: dict[str, Any], registry: dict[str, Any]) -> dict[str, Any]:
    root = Path(root).resolve(strict=True); errors: list[str] = []; facts: dict[str, Any] = {}
    errors.extend(f"Build State: {item}" for item in validate_state(state)["errors"]); errors.extend(f"Artifact Registry: {item}" for item in validate_registry(registry, root)["errors"])
    stage = state.get("current_stage")
    if stage in ORDINARY_STAGE_ROLES:
        try:
            expected_handoff = build_expected_semantic_handoff(root, state, registry)
            errors.extend(f"semantic handoff: {item}" for item in verify_semantic_handoff_exact(root, expected_handoff))
        except (OSError, ValueError) as exc:
            errors.append(f"semantic handoff regeneration failed: {exc}")
    if result.get("status") == "completed" and result.get("next_stage") not in TRANSITIONS.get(stage, set()): errors.append("next_stage is not allowed by the frozen transition graph")
    submitted = _submitted(root, result, errors)
    if stage == "revision_audit":
        pass  # conditional exact artifact sets are enforced by the Revision Audit Gate after canonical reduction
    elif result.get("status") == "completed" and not (stage == "validation_execution" and result.get("next_stage") == "finalize" and not submitted):
        missing = sorted(REQUIRED_ARTIFACT_KINDS.get(stage, set()) - set(submitted))
        if missing: errors.append(f"stage submission missing required artifacts: {missing}")
    elif stage == "validation_execution":
        if submitted: errors.append("blocked Validation Execution must not register partial merged artifacts")
    elif set(submitted) != REQUIRED_ARTIFACT_KINDS.get(stage, set()):
        errors.append("blocked Stage Result artifacts must be the exact stage artifact set")
    if stage == "inventory":
        import copy as _copy

        from .artifact_registry import register_artifacts
        from .run_request_authority import validate_run_request_bindings

        projected_registry = registry
        if result.get("status") == "completed" and set(submitted) == REQUIRED_ARTIFACT_KINDS["inventory"]:
            # Round 4.3.3.2: read-only in-memory rehearsal.  The Gate verifies
            # the five-input authorities against a projected Registry built by
            # the SAME register_artifacts() that advance() will run afterwards,
            # so the real registration must reproduce identical added IDs.
            try:
                projected_registry, _ = register_artifacts(
                    root, _copy.deepcopy(registry),
                    [{"kind": kind, "path": submitted[kind].relative_to(root.resolve()).as_posix()} for kind in sorted(REQUIRED_ARTIFACT_KINDS["inventory"])],
                    stage="inventory", role=result.get("role") or "orchestrator", iteration=0,
                )
            except (OSError, ValueError) as exc:
                errors.append(f"Inventory projected registration failed: {exc}")
        errors.extend(validate_run_request_bindings(root, state, projected_registry))
        if result.get("status") == "completed" and set(submitted) != REQUIRED_ARTIFACT_KINDS["inventory"]: errors.append("Inventory must submit exactly the five-input registration artifacts")
    elif stage == "mechanical_setup":
        from .run_request_authority import validate_run_request_bindings

        errors.extend(validate_run_request_bindings(root))
        if REQUIRED_ARTIFACT_KINDS["mechanical_setup"] <= set(submitted):
            registration = _registered(root, state, registry, "dataset_registration", errors); contract = _registered(root, state, registry, "dataset_task_contract", errors); validator = _registered(root, state, registry, "dataset_validator", errors); evaluator = _registered(root, state, registry, "dataset_evaluator", errors)
            if all(path is not None for path in (registration, contract, validator, evaluator)):
                with tempfile.TemporaryDirectory(prefix="creator-setup-gate-") as directory:
                    temp = Path(directory)
                    try:
                        run_setup(workspace=temp, registration=registration, contract_path=contract, validator=validator, evaluator=evaluator, normalized_training=Path("parsed/training.jsonl"), normalized_validation=Path("parsed/validation.jsonl"), validation_input=Path("parsed/validation_input.jsonl"), loader_report=Path("reports/loader.json"), manifest_path=Path("reports/manifest.json"), setup_report=Path("reports/setup.json"))
                        comparisons = {"normalized_training": temp / "parsed/training.jsonl", "normalized_validation": temp / "parsed/validation.jsonl", "validation_input": temp / "parsed/validation_input.jsonl", "mechanical_manifest": temp / "reports/manifest.json", "mechanical_setup_report": temp / "reports/setup.json"}
                        for kind, expected in comparisons.items():
                            if kind not in submitted or submitted[kind].read_bytes() != expected.read_bytes(): errors.append(f"submitted {kind} differs from independent Mechanical Setup")
                    except (OSError, ValueError) as exc: errors.append(f"independent Mechanical Setup failed: {exc}")
    elif stage == "rule_induction" and result.get("status") in {"completed", "blocked"}:
        dossier = _json(submitted.get("induction_dossier"), "induction dossier", errors); candidates = _json(submitted.get("rule_candidates"), "rule candidates", errors); contract = _json(_registered(root, state, registry, "dataset_task_contract", errors), "Task Contract", errors)
        if isinstance(dossier, dict): errors.extend(validate_induction_dossier(dossier)["errors"])
        if isinstance(candidates, dict) and isinstance(contract, dict): errors.extend(validate_rule_candidates(candidates, targets=set(contract.get("targets", [])), dossier=dossier)["errors"])
        has_rules = isinstance(candidates, dict) and bool(candidates.get("rules"))
        findings = isinstance(dossier, dict) and bool(dossier.get("no_generalizable_pattern_findings"))
        if result.get("status") == "blocked":
            if has_rules or not findings: errors.append("Rule Induction may block only without Candidates and with non-empty no_generalizable_pattern_findings")
        elif has_rules:
            if result.get("next_stage") != "rule_audit": errors.append("Rule Induction with Candidates must advance to rule_audit")
        else:
            if not findings: errors.append("Rule Induction without Candidates requires non-empty no_generalizable_pattern_findings")
            if result.get("next_stage") != "finalize": errors.append("Rule Induction without Candidates must advance to finalize")
    elif stage == "revision_induction" and result.get("status") in {"completed", "blocked"}:
        dossier = _json(submitted.get("revision_dossier"), "revision dossier", errors); candidates = _json(submitted.get("revision_candidates"), "revision candidates", errors)
        contract = _json(_registered(root, state, registry, "dataset_task_contract", errors), "Task Contract", errors); training = _jsonl(_registered(root, state, registry, "normalized_training", errors), "normalized Training", errors)
        projection = _project_error_report(root, state, registry, errors)
        if isinstance(dossier, dict) and isinstance(projection, dict) and isinstance(contract, dict) and isinstance(training, list) and training:
            capabilities = {"fields": contract.get("query_fields", []), "operations": contract.get("query_operations", []), "task_contract": contract}
            errors.extend(validate_revision_dossier(dossier, projection, training, capabilities, contract))
        if result.get("status") == "blocked":
            has_rules = isinstance(candidates, dict) and bool(candidates.get("candidates"))
            findings = isinstance(dossier, dict) and bool(dossier.get("no_publishable_revision_findings"))
            if has_rules or not findings: errors.append("Revision Induction may block only without Candidates and with non-empty no_publishable_revision_findings")
            return {**make_report(errors, [], []), "gate_facts": facts}
        if isinstance(candidates, dict) and candidates.get("candidates"):
            try: previous_audit, _, _ = resolve_current_formal_audit(root, state=state, registry=registry)
            except ValueError as exc:
                previous_audit = None; errors.append(f"current Formal Audit authority: {exc}")
            if previous_audit is not None:
                errors.extend(validate_revision_candidates(candidates, previous_audit))
                for item in candidates["candidates"]:
                    if isinstance(item, dict): errors.extend(validate_candidate_lineage(item, dossier=dossier) if isinstance(dossier, dict) else ["candidate lineage requires the Revision dossier"])
        if result.get("status") == "completed":
            has_candidates = isinstance(candidates, dict) and bool(candidates.get("candidates"))
            no_progress = isinstance(dossier, dict) and bool(dossier.get("no_publishable_revision_findings"))
            if has_candidates:
                if no_progress: errors.append("Revision Induction with Candidates cannot also claim no publishable revision findings")
                if result.get("next_stage") != "revision_audit": errors.append("Revision Induction with Candidates must advance to revision_audit")
            else:
                if not no_progress: errors.append("Revision Induction without Candidates requires non-empty no_publishable_revision_findings")
                elif isinstance(projection, dict): errors.extend(validate_no_publishable_revision_closure(dossier, projection))
                if result.get("next_stage") != "finalize": errors.append("Revision Induction without Candidates must advance to finalize")
    elif stage == "rule_audit" and result.get("status") in {"completed", "blocked"}: facts.update(_audit_gate(root, state, registry, submitted, errors, result))
    elif stage == "revision_audit" and result.get("status") in {"completed", "blocked"}: facts.update(_revision_gate(root, state, registry, submitted, errors, result))
    elif stage == "skill_assembly" and REQUIRED_ARTIFACT_KINDS["skill_assembly"] <= set(submitted):
        contract_path = _registered(root, state, registry, "dataset_task_contract", errors); manifest_path = _registered(root, state, registry, "mechanical_manifest", errors); validator = _registered(root, state, registry, "dataset_validator", errors)
        try: _audit_json, _, audit_path = resolve_current_formal_audit(root, state=state, registry=registry)
        except ValueError as exc: audit_path = None; errors.append(f"current Formal Audit authority: {exc}")
        if all(path is not None for path in (contract_path, manifest_path, validator, audit_path)):
            with tempfile.TemporaryDirectory(prefix="creator-skill-gate-") as directory:
                rebuilt = Path(directory) / "skill"
                try:
                    expected_receipt = build_annotation_skill(load_json(contract_path), load_json(manifest_path), load_json(audit_path), validator, Path(__file__).with_name("validator_harness.py"), rebuilt)
                    if snapshot_tree(rebuilt) != snapshot_tree(submitted["skill_version"]): errors.append("submitted Skill differs from fixed Skill Assembly")
                    if _json(submitted.get("rule_compilation"), "rule compilation", errors) != expected_receipt: errors.append("rule compilation differs from fixed Skill Assembly")
                except (OSError, ValueError) as exc: errors.append(f"fixed Skill Assembly failed: {exc}")
    elif stage == "validation_execution" and result.get("status") in {"completed", "blocked"}:
        if not submitted:
            terminal = validation_terminal_status(root, state, registry)
            errors.extend(terminal["errors"])
            status = terminal.get("status")
            prior_valid = state["iteration"].get("best_version") is not None
            if status == "no_progress":
                if prior_valid:
                    if result.get("status") != "completed" or result.get("next_stage") != "finalize": errors.append("terminal shard no-progress with a prior scored version must complete to finalize")
                elif result.get("status") != "blocked": errors.append("terminal shard no-progress without a prior scored version must block")
            elif status == "fatal":
                if result.get("status") != "blocked": errors.append("terminal shard fatal must block")
            else:
                errors.append("Validation Execution without merged artifacts requires terminal shard no-progress or fatal")
            facts = {"valid_run": False, "fatal": status == "fatal", "validator_passed": False, "counts": None, "shard_status": status}
        else:
            predictions = submitted.get("predictions"); report_path = submitted.get("validator_report"); receipt_path = submitted.get("execution_receipt")
            if all(path is not None for path in (predictions, report_path, receipt_path)):
                collection = validate_collected_outputs(root, state, registry, predictions=predictions, validator_report=report_path, execution_receipt=receipt_path)
                errors.extend(collection["errors"])
                if result.get("next_stage") != "validation_evaluation": errors.append("completed Validation shard collection must advance to validation_evaluation")
                facts = {"valid_run": collection["valid"], "fatal": False, "validator_passed": collection["valid"], "counts": collection.get("counts"), "shard_count": collection.get("shard_count")}
    elif stage == "validation_evaluation" and result.get("status") in {"completed", "blocked"}:
        evaluator = _registered(root, state, registry, "dataset_evaluator", errors); predictions = _registered(root, state, registry, "predictions", errors); validator_report_path = _registered(root, state, registry, "validator_report", errors); unified = _validation_source(root, state, registry, errors); submitted_report = _json(submitted.get("evaluation_report"), "Evaluation report", errors)
        validator_report = _json(validator_report_path, "registered Validator report", errors)
        if all(path is not None for path in (evaluator, predictions, unified)) and isinstance(validator_report, dict):
            counts = validator_report.get("counts"); workflow = counts if isinstance(counts, dict) else {}
            expected, code = run_plugin_evaluation_from_unified(evaluator, unified, predictions, f"v{state['iteration']['current']}", workflow)
            if submitted_report != expected: errors.append("Evaluation report differs from independent Evaluator Harness rerun")
            if code == 0 and result.get("status") != "completed": errors.append("a valid Evaluation cannot be blocked")
            if code != 0:
                if result.get("status") == "completed":
                    if result.get("next_stage") != "finalize": errors.append("a failed Evaluation may finalize only the prior best version")
                    if state["iteration"].get("best_version") is None: errors.append("no valid/scored version exists; a failed Evaluation cannot finalize")
                elif result.get("status") != "blocked":
                    errors.append("Evaluator failure requires blocked or prior-best finalization")
            facts = {"valid_run": code == 0, "metric_value": expected.get("primary_metric", {}).get("value"), "metric_name": expected.get("primary_metric", {}).get("name"), "difference_count": len(expected.get("semantic_errors", []))}
    elif stage == "semantic_error_analysis" and result.get("status") in {"completed", "blocked"}:
        if result.get("status") == "blocked": errors.append("Semantic Error Analysis cannot block; route by the reliable-revision-trigger fact")
        evaluation = _json(_registered(root, state, registry, "evaluation_report", errors), "Evaluation report", errors); report = _json(submitted.get("error_report"), "Error Report", errors)
        if isinstance(evaluation, dict) and isinstance(report, dict):
            errors.extend(validate_error_report(report, evaluation.get("semantic_errors")))
            reliable = has_reliable_revision_trigger(report)
            if result.get("status") == "completed":
                if result.get("next_stage") == "finalize" and reliable: errors.append("a reliable revision trigger must continue to revision_induction")
                if result.get("next_stage") == "revision_induction" and not reliable: errors.append("without a reliable revision trigger the Error Analysis round must finalize")
    elif stage == "finalize" and result.get("status") == "completed": errors.extend(validate_staged_finalize(root, result.get("artifacts", [])))
    return {**make_report(errors, [], []), "gate_facts": facts}


def get_stage_validator(stage: str):
    if stage == "complete": raise KeyError(stage)
    return validate_stage_submission
