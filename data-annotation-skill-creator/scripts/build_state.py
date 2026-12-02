"""Creator v4 build state machine.

Only the five-input, pre-AI mechanical boundary and the audited semantic
publication stages are reachable.  Protocol outcome labels are report facts,
not build-state statuses.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
from pathlib import Path
from typing import Any

try:
    from .annotation_common import atomic_dump_json, load_json, make_report, resolve_relative_path, utc_now
    from .artifact_registry import allowed_outputs, load_registry, new_registry, persist_registry, register_artifacts
except ImportError:  # pragma: no cover
    from annotation_common import atomic_dump_json, load_json, make_report, resolve_relative_path, utc_now
    from artifact_registry import allowed_outputs, load_registry, new_registry, persist_registry, register_artifacts

STATE_SCHEMA = "creator-build-state-v4"
RESULT_SCHEMA = "creator-stage-result-v1"
MODES = {"create"}
STATUSES = {"active", "paused_for_handoff", "blocked", "complete"}
ARTIFACT_ID = re.compile(r"^artifact-[0-9]{4,}$")
STAGES = (
    "inventory", "mechanical_setup", "rule_induction", "rule_audit", "skill_assembly",
    "validation_execution", "validation_evaluation", "semantic_error_analysis",
    "revision_induction", "revision_audit", "finalize", "complete",
)
ROLE_BY_STAGE = {
    "inventory": "orchestrator", "mechanical_setup": "orchestrator", "rule_induction": "rule_inducer",
    "rule_audit": "orchestrator", "skill_assembly": "orchestrator", "validation_execution": "orchestrator",
    "validation_evaluation": "orchestrator", "semantic_error_analysis": "error_analyst",
    "revision_induction": "rule_inducer", "revision_audit": "orchestrator", "finalize": "orchestrator", "complete": None,
}
TRANSITIONS = {
    "inventory": {"mechanical_setup"},
    "mechanical_setup": {"rule_induction"},
    "rule_induction": {"rule_audit"},
    "rule_audit": {"skill_assembly"},
    "skill_assembly": {"validation_execution"},
    "validation_execution": {"validation_evaluation", "finalize"},
    "validation_evaluation": {"semantic_error_analysis", "finalize"},
    "semantic_error_analysis": {"revision_induction", "finalize"},
    "revision_induction": {"revision_audit", "finalize"},
    "revision_audit": {"skill_assembly", "finalize"},
    "finalize": {"complete"},
    "complete": set(),
}
REQUIRED_ARTIFACT_KINDS = {
    "inventory": {"dataset_registration", "dataset_validator", "dataset_evaluator", "dataset_task_contract"},
    "mechanical_setup": {"normalized_training", "normalized_validation", "validation_input", "mechanical_manifest", "mechanical_setup_report"},
    "rule_induction": {"induction_dossier", "rule_candidates"},
    "rule_audit": {"rule_audit"},
    "skill_assembly": {"skill_version", "rule_compilation"},
    "validation_execution": {"predictions", "validator_report", "execution_receipt"},
    "validation_evaluation": {"evaluation_report"},
    "semantic_error_analysis": {"error_report"},
    "revision_induction": {"revision_dossier", "revision_candidates"},
    "revision_audit": {"revision_audit"},
    "finalize": {"version_selection", "frozen_skill", "zip", "build_summary"},
    "complete": set(),
}

def access_policy(stage: str) -> dict[str, Any]:
    role = ROLE_BY_STAGE.get(stage)
    try:
        from .artifact_registry import allowed_inputs
    except ImportError:
        from artifact_registry import allowed_inputs
    return {"role": role, "input_artifact_types": sorted(allowed_inputs(stage, role)), "output_artifact_types": sorted(allowed_outputs(stage, role))}

def new_state(build_id: str, mode: str = "create") -> dict[str, Any]:
    if not isinstance(build_id, str) or not build_id.strip(): raise ValueError("build_id must be non-empty")
    if mode not in MODES: raise ValueError(f"mode must be one of {sorted(MODES)}")
    return {
        "schema_version": STATE_SCHEMA, "build_id": build_id.strip(), "mode": mode, "status": "active",
        "current_stage": "inventory", "completed_stages": [], "next_role": ROLE_BY_STAGE["inventory"],
        "iteration": {"current": 0, "maximum": 2, "minimum_improvement": 0.01, "best_version": None, "best_metric": None, "metric_name": None, "last_delta": None},
        "artifacts": {}, "artifact_registry": "artifact_registry.json", "handoff": None,
        "stop_reason": None, "resume_history": [], "updated_at": utc_now(),
    }

def _relative(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip(): return False
    candidate = value.replace("\\", "/")
    path = Path(candidate)
    return not path.is_absolute() and ".." not in path.parts

def validate_state(state: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(state, dict): return make_report(["build state must be an object"], [])
    if state.get("schema_version") != STATE_SCHEMA: errors.append(f"schema_version must be {STATE_SCHEMA}")
    if not isinstance(state.get("build_id"), str) or not state["build_id"].strip(): errors.append("build_id must be non-empty")
    if state.get("mode") not in MODES: errors.append("mode must be create")
    if state.get("status") not in STATUSES: errors.append("status is invalid")
    stage = state.get("current_stage")
    if stage not in STAGES: errors.append("current_stage is invalid")
    if state.get("status") == "complete":
        if stage != "complete" or state.get("next_role") is not None: errors.append("complete state must end at complete with null next_role")
    elif stage in STAGES and state.get("next_role") != ROLE_BY_STAGE[stage]: errors.append(f"next_role must be {ROLE_BY_STAGE[stage]!r}")
    if state.get("artifact_registry") != "artifact_registry.json": errors.append("artifact_registry must be artifact_registry.json")
    completed = state.get("completed_stages")
    if not isinstance(completed, list): errors.append("completed_stages must be an array")
    else:
        seen: list[str] = []
        for i, receipt in enumerate(completed):
            if not isinstance(receipt, dict): errors.append(f"completed_stages[{i}] must be an object"); continue
            st = receipt.get("stage")
            if st not in STAGES or st == "complete": errors.append(f"completed_stages[{i}].stage is invalid"); continue
            if receipt.get("role") != ROLE_BY_STAGE[st]: errors.append(f"completed_stages[{i}].role is inconsistent")
            if not isinstance(receipt.get("iteration"), int) or receipt["iteration"] not in {0, 1, 2}: errors.append(f"completed_stages[{i}].iteration is invalid")
            if not _relative(receipt.get("result")): errors.append(f"completed_stages[{i}].result must be relative")
            if not isinstance(receipt.get("artifact_ids"), list) or not all(isinstance(x, str) and ARTIFACT_ID.fullmatch(x) for x in receipt.get("artifact_ids", [])): errors.append(f"completed_stages[{i}].artifact_ids invalid")
            seen.append(st)
        if seen:
            if seen[0] != "inventory": errors.append("first completed stage must be inventory")
            for a, b in zip(seen, seen[1:]):
                if b not in TRANSITIONS[a]: errors.append(f"illegal completed-stage sequence: {a} -> {b}")
            if stage != "complete" and stage not in TRANSITIONS.get(seen[-1], set()): errors.append(f"current_stage {stage} cannot follow {seen[-1]}")
        elif stage != "inventory": errors.append("new build must remain at inventory")
    iteration = state.get("iteration")
    if not isinstance(iteration, dict): errors.append("iteration must be an object")
    else:
        if not isinstance(iteration.get("current"), int) or iteration["current"] not in {0, 1, 2}: errors.append("iteration.current invalid")
        if iteration.get("maximum") != 2: errors.append("iteration.maximum must be 2")
        if abs(float(iteration.get("minimum_improvement", -1)) - 0.01) > 1e-12: errors.append("iteration.minimum_improvement must be 0.01")
        metric = iteration.get("best_metric")
        if metric is not None and (not isinstance(metric, (int, float)) or isinstance(metric, bool) or not 0 <= float(metric) <= 1): errors.append("best_metric invalid")
    artifacts = state.get("artifacts")
    if not isinstance(artifacts, dict): errors.append("artifacts must be an object")
    else:
        for kind, aid in artifacts.items():
            if not isinstance(kind, str) or not isinstance(aid, str) or not ARTIFACT_ID.fullmatch(aid): errors.append("artifact map contains invalid ID"); break
    if not isinstance(state.get("resume_history"), list): errors.append("resume_history must be an array")
    return make_report(errors, [], [f"stage={stage}", f"status={state.get('status')}"])

def validate_stage_result(result: Any, state: dict[str, Any], workspace: Path) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(result, dict): return make_report(["stage result must be an object"], [])
    if result.get("schema_version") != RESULT_SCHEMA: errors.append(f"stage result schema_version must be {RESULT_SCHEMA}")
    stage, role = state.get("current_stage"), state.get("next_role")
    if result.get("stage") != stage: errors.append("stage result does not match current_stage")
    if result.get("role") != role: errors.append("stage result role does not match next_role")
    status = result.get("status")
    if status not in {"completed", "blocked"}: errors.append("status must be completed or blocked")
    if not isinstance(result.get("checks"), list): errors.append("checks must be an array")
    if not isinstance(result.get("unresolved_questions"), list): errors.append("unresolved_questions must be an array")
    artifacts = result.get("artifacts")
    if not isinstance(artifacts, list): errors.append("artifacts must be an array")
    else:
        kinds: set[str] = set()
        for i, item in enumerate(artifacts):
            if not isinstance(item, dict): errors.append(f"artifacts[{i}] must be an object"); continue
            kind, path = item.get("kind"), item.get("path")
            if not isinstance(kind, str) or not kind or kind in kinds: errors.append(f"artifacts[{i}].kind must be unique"); continue
            kinds.add(kind)
            if kind not in allowed_outputs(stage, role): errors.append(f"stage {stage}/{role} cannot output {kind}")
            try: resolve_relative_path(workspace, path, must_exist=True)
            except (OSError, TypeError, ValueError) as exc: errors.append(f"artifacts[{i}].path invalid: {exc}")
        validation_prior_best_fallback = stage == "validation_execution" and result.get("next_stage") == "finalize" and not kinds
        if status == "completed" and not validation_prior_best_fallback:
            missing = sorted(REQUIRED_ARTIFACT_KINDS.get(stage, set()) - kinds)
            if missing: errors.append(f"missing required artifacts: {missing}")
    if status == "completed":
        if result.get("next_stage") not in TRANSITIONS.get(stage, set()): errors.append(f"next_stage must be one of {sorted(TRANSITIONS.get(stage, set()))}")
    elif not isinstance(result.get("reason"), str) or not result["reason"].strip(): errors.append("blocked result requires reason")
    return make_report(errors, [])

def initialize(workspace: Path, build_id: str, mode: str = "create", *, overwrite: bool = False) -> dict[str, Any]:
    root = workspace.resolve(); root.mkdir(parents=True, exist_ok=True); state_path = root / "build_state.json"; registry_path = root / "artifact_registry.json"
    if (state_path.exists() or registry_path.exists()) and not overwrite: raise ValueError("build state or registry already exists")
    state = new_state(build_id, mode); atomic_dump_json(state_path, state); atomic_dump_json(registry_path, new_registry()); return state

def advance(workspace: Path, result_path: Path) -> dict[str, Any]:
    root = workspace.resolve(); state_path = root / "build_state.json"; state = load_json(state_path); sr = validate_state(state)
    original_state = copy.deepcopy(state)
    if not sr["valid"]: raise ValueError("invalid build state: " + "; ".join(sr["errors"]))
    if state["status"] not in {"active", "paused_for_handoff"}: raise ValueError(f"cannot advance build with status {state['status']}")
    resolved_result = result_path.resolve(); resolved_result.relative_to(root); result = load_json(resolved_result); rr = validate_stage_result(result, state, root)
    if not rr["valid"]: raise ValueError("invalid stage result: " + "; ".join(rr["errors"]))
    try:
        from .stage_validators import validate_stage_submission
    except ImportError:  # pragma: no cover
        from stage_validators import validate_stage_submission
    registry = load_registry(root)
    submission = validate_stage_submission(root, state, result, registry)
    if not submission.get("valid", False): raise ValueError("stage content validation failed: " + "; ".join(submission.get("errors", [])))
    if result["status"] == "blocked" or result.get("unresolved_questions"):
        state["status"] = "blocked"
        state["stop_reason"] = (
            result.get("reason", "").strip()
            if result["status"] == "blocked"
            else "stage has unresolved material questions"
        )
        state["updated_at"] = utc_now()
        atomic_dump_json(state_path, state)
        return state
    stage, next_stage = state["current_stage"], result["next_stage"]
    facts = submission.get("gate_facts", {}) if isinstance(submission.get("gate_facts", {}), dict) else {}
    iteration = state["iteration"]
    if stage in {"validation_execution", "validation_evaluation"}:
        valid_run = facts.get("valid_run")
        prior_valid = iteration.get("best_version") is not None
        if stage == "validation_execution":
            if valid_run is False and facts.get("fatal"):
                raise ValueError("fatal Validator/Harness failure must block the build")
            if valid_run is True and next_stage != "validation_evaluation":
                raise ValueError("a Validator-passed run must proceed to validation_evaluation")
            if valid_run is False and (next_stage != "finalize" or not prior_valid):
                raise ValueError("a no-progress Validator termination may finalize only a prior scored version")
        else:
            if valid_run is True:
                metric = facts.get("metric_value")
                metric_name = facts.get("metric_name")
                if not isinstance(metric, (int, float)) or isinstance(metric, bool) or not 0 <= float(metric) <= 1 or not isinstance(metric_name, str) or not metric_name:
                    raise ValueError("valid Evaluation requires metric_name and metric_value")
                if iteration.get("metric_name") not in {None, metric_name}: raise ValueError("all versions must use one primary metric")
                previous = iteration.get("best_metric")
                iteration["metric_name"] = metric_name
                iteration["last_delta"] = None if previous is None else round(float(metric) - float(previous), 12)
                if previous is None or float(metric) > float(previous):
                    iteration["best_metric"] = float(metric); iteration["best_version"] = f"v{iteration['current']}"
                if next_stage == "semantic_error_analysis" and iteration["current"] == 1 and (iteration["last_delta"] is None or iteration["last_delta"] < iteration["minimum_improvement"]):
                    raise ValueError("v1 may continue to Error Analysis only after a 0.01 improvement")
                if next_stage == "semantic_error_analysis" and facts.get("difference_count") == 0:
                    raise ValueError("a perfect Evaluation must proceed directly to finalize")
                if iteration["current"] >= iteration["maximum"] and next_stage == "semantic_error_analysis":
                    raise ValueError("v2 must proceed directly to finalize")
            elif next_stage != "finalize" or not prior_valid:
                raise ValueError("a failed Evaluation may finalize only a prior scored version")
    if stage == "finalize" and iteration.get("best_version") is None:
        raise ValueError("cannot finalize without a valid/scored version")
    registration_iteration = state["iteration"]["current"]
    if stage == "revision_audit":
        attempt = facts.get("artifact_producer_iteration")
        if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt != state["iteration"]["current"] + 1:
            raise ValueError("Revision Audit Gate did not certify the attempt iteration")
        if next_stage == "skill_assembly":
            if state["iteration"]["current"] >= state["iteration"]["maximum"]: raise ValueError("cannot create a Skill version after v2")
            state["iteration"]["current"] += 1
            registration_iteration = state["iteration"]["current"]
        else:
            registration_iteration = attempt
    promoted_finalize = False
    if stage == "finalize":
        try:
            from .finalize_build import promote_staged_finalize
        except ImportError:  # pragma: no cover
            from finalize_build import promote_staged_finalize
        result = dict(result)
        result["artifacts"] = promote_staged_finalize(root, result["artifacts"])
        promoted_finalize = True
    try:
        updated_registry, added = register_artifacts(root, registry, result["artifacts"], stage=stage, role=result["role"], iteration=registration_iteration)
    except Exception:
        if promoted_finalize: shutil.rmtree(root / "final", ignore_errors=True)
        raise
    for entry in added: state["artifacts"][entry["artifact_type"]] = entry["artifact_id"]
    state["completed_stages"].append({"stage": stage, "iteration": registration_iteration, "role": result["role"], "result": resolved_result.relative_to(root).as_posix(), "artifact_ids": [x["artifact_id"] for x in added], "completed_at": utc_now()})
    state["current_stage"] = next_stage; state["next_role"] = ROLE_BY_STAGE[next_stage]; state["handoff"] = None; state["stop_reason"] = None; state["status"] = "complete" if next_stage == "complete" else "active"; state["updated_at"] = utc_now()
    try:
        persist_registry(root, updated_registry); atomic_dump_json(state_path, state)
    except Exception:
        atomic_dump_json(root / "artifact_registry.json", registry); atomic_dump_json(state_path, original_state)
        if promoted_finalize: shutil.rmtree(root / "final", ignore_errors=True)
        raise
    return state

def resume(workspace: Path, reason: str) -> dict[str, Any]:
    root = workspace.resolve(); state = load_json(root / "build_state.json"); report = validate_state(state)
    if not report["valid"]: raise ValueError("invalid build state: " + "; ".join(report["errors"]))
    if state["status"] != "blocked": raise ValueError("only blocked builds can be resumed")
    if not isinstance(reason, str) or not reason.strip(): raise ValueError("resume reason must be non-empty")
    state["resume_history"].append({"reason": reason.strip(), "resumed_at": utc_now()}); state["status"] = "active"; state["stop_reason"] = None; state["updated_at"] = utc_now(); atomic_dump_json(root / "build_state.json", state); return state

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__); sub = parser.add_subparsers(dest="command", required=True)
    # Round 4.3.3.1: the public ``init`` command was retired on purpose —
    # scripts/initialize_run.py is the only Formal initialization entrance.
    check = sub.add_parser("validate"); check.add_argument("workspace", type=Path)
    move = sub.add_parser("advance"); move.add_argument("workspace", type=Path); move.add_argument("--result", type=Path, required=True)
    restart = sub.add_parser("resume"); restart.add_argument("workspace", type=Path); restart.add_argument("--reason", required=True)
    args = parser.parse_args()
    try:
        value = validate_state(load_json(args.workspace / "build_state.json")) if args.command == "validate" else advance(args.workspace, args.result) if args.command == "advance" else resume(args.workspace, args.reason)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc: parser.exit(1, f"build state operation failed: {exc}\n")
    print(json.dumps(value, ensure_ascii=False, indent=2));
    if args.command == "validate" and not value["valid"]: raise SystemExit(1)

if __name__ == "__main__": main()
