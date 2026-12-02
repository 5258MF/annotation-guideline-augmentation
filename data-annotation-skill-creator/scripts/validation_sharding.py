"""Deterministic Validation fan-out/fan-in authority.

Validation execution is an orchestrator-owned composite stage.  Creator fixed
code partitions the registered Gold-free Validation input into contiguous
shards, emits one exact annotation-runner handoff per shard, verifies each
shard by independently replaying the registered Dataset Validator, and merges
only Validator-passed shards.  The merged file is never revalidated as a full
dataset: shard Validator closure + deterministic coverage is the authority.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.annotation_common import load_json, make_report, resolve_relative_path
from scripts.artifact_registry import load_registry
from scripts.build_state import validate_state
from scripts.execution_receipt import build_sharded_execution_receipt, validate_execution_receipt
from scripts.validator_harness import run_plugin_validation


FANOUT_SCHEMA = "creator-validation-fanout-manifest-v1"
HANDOFF_SCHEMA = "creator-validation-shard-handoff-v1"
DEFAULT_SHARD_SIZE = 30
BASE_DIR = "execution/validation_shards/v{r}"
FANOUT_NAME = "fanout_manifest.json"
HANDOFF_ROOT = "handoffs/validation_execution-v{r}"
SCRATCH_ROOT = "execution/subagent_scratch"

SHARD_FIELDS = {
    "shard_id", "start_index", "end_index_exclusive", "record_count",
    "input_relative_path", "input_sha256", "handoff_relative_path",
    "delegation_id", "predictions_relative_path", "validator_report_relative_path",
    "execution_receipt_relative_path",
}


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _write_exact(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.is_symlink() or not path.is_file() or path.read_bytes() != payload:
            raise ValueError(f"existing validation-shard authority differs from deterministic regeneration: {path}")
        return
    if path.is_symlink():
        raise ValueError(f"validation-shard authority path is a symlink: {path}")
    with path.open("xb") as handle:
        handle.write(payload)


def _entry(state: dict[str, Any], registry: dict[str, Any], kind: str) -> dict[str, Any]:
    artifact_id = state.get("artifacts", {}).get(kind)
    item = next((row for row in registry.get("artifacts", []) if row.get("artifact_id") == artifact_id and row.get("artifact_type") == kind), None)
    if not isinstance(item, dict):
        raise ValueError(f"current {kind} artifact is missing from Registry")
    return item


def _authorities(root: Path, state: dict[str, Any], registry: dict[str, Any]) -> dict[str, Any]:
    if state.get("current_stage") != "validation_execution" or state.get("next_role") != "orchestrator":
        raise ValueError("Validation sharding requires current validation_execution/orchestrator state")
    skill_entry = _entry(state, registry, "skill_version")
    input_entry = _entry(state, registry, "validation_input")
    validator_entry = _entry(state, registry, "dataset_validator")
    skill = resolve_relative_path(root, skill_entry["path"], must_exist=True)
    validation_input = resolve_relative_path(root, input_entry["path"], must_exist=True)
    validator = resolve_relative_path(root, validator_entry["path"], must_exist=True)
    if not skill.is_dir() or skill.is_symlink():
        raise ValueError("current Skill must be a regular directory")
    plugin = skill / "scripts" / "dataset_validator.py"
    harness = skill / "scripts" / "validate_output.py"
    if not plugin.is_file() or plugin.is_symlink() or plugin.read_bytes() != validator.read_bytes():
        raise ValueError("Skill Dataset Validator differs from registered Dataset Validator")
    if not harness.is_file() or harness.is_symlink():
        raise ValueError("Skill Validator Harness is missing")
    return {
        "skill_entry": skill_entry, "input_entry": input_entry, "validator_entry": validator_entry,
        "skill": skill, "validation_input": validation_input, "validator": validator,
        "plugin": plugin, "harness": harness,
    }


def _registered_entry_for_iteration(registry: dict[str, Any], kind: str, iteration: int | None = None) -> dict[str, Any]:
    matches = [
        row for row in registry.get("artifacts", [])
        if isinstance(row, dict) and row.get("artifact_type") == kind
        and (iteration is None or row.get("iteration") == iteration)
    ]
    if len(matches) != 1:
        suffix = "" if iteration is None else f" for v{iteration}"
        raise ValueError(f"expected exactly one registered {kind}{suffix}")
    return matches[0]


def _authorities_for_iteration(root: Path, registry: dict[str, Any], iteration: int) -> dict[str, Any]:
    skill_entry = _registered_entry_for_iteration(registry, "skill_version", iteration)
    input_entry = _registered_entry_for_iteration(registry, "validation_input")
    validator_entry = _registered_entry_for_iteration(registry, "dataset_validator")
    skill = resolve_relative_path(root, skill_entry["path"], must_exist=True)
    validation_input = resolve_relative_path(root, input_entry["path"], must_exist=True)
    validator = resolve_relative_path(root, validator_entry["path"], must_exist=True)
    if skill.is_symlink() or not skill.is_dir(): raise ValueError("registered Skill must be a regular directory")
    plugin = skill / "scripts/dataset_validator.py"; harness = skill / "scripts/validate_output.py"
    if plugin.is_symlink() or not plugin.is_file() or plugin.read_bytes() != validator.read_bytes():
        raise ValueError("Skill Dataset Validator differs from registered Dataset Validator")
    if harness.is_symlink() or not harness.is_file(): raise ValueError("Skill Validator Harness is missing")
    return {
        "skill_entry": skill_entry, "input_entry": input_entry, "validator_entry": validator_entry,
        "skill": skill, "validation_input": validation_input, "validator": validator,
        "plugin": plugin, "harness": harness,
    }


def _validation_lines(path: Path) -> list[str]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Validation input must be a regular file")
    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    if not lines:
        raise ValueError("Validation input must contain at least one record")
    for index, line in enumerate(lines):
        if not line:
            raise ValueError(f"Validation input contains a blank row at index {index}")
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Validation input row {index} is not JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"Validation input row {index} must be an object")
    return lines


def shard_delegation_id(iteration: int, shard_index: int) -> str:
    return f"validation_execution-v{iteration}-annotation_runner-shard-{shard_index:04d}"


def _shard_task(agent_instructions: str) -> str:
    return """# Validation shard handoff

Execute this exact handoff in a fresh independent annotation-runner child.

The current published Skill identified in `input_manifest.json` is the sole semantic annotation authority. Read the Skill and apply it to every record in this shard. The parent orchestrator must not restate or replace the Skill's semantic authority.

Write Predictions only to `predictions_absolute`. Choose your own execution method: direct reasoning, batching, helper scripts, regexes, lexicons or other local tooling are all allowed when they implement the published Skill. Do not derive a new semantic policy from this Validation shard.

After every prediction attempt, run the exact Dataset Validator prefix in `validator_cli.prefix_argv` and append `--report <path>`. Intermediate reports use the declared attempt pattern; the terminating report is `validator_cli.final_report_absolute`. Exit 1 remains inside this same child: repair only affected records and rerun. Exit 2 is terminal fatal. If the same normalized non-empty issue set repeats, terminal decision is no_progress.

Write the exact `creator-execution-receipt-v1` shard receipt at `execution_receipt_absolute`, referencing every Validator attempt with workspace-relative report paths. Before returning, run `self_check_argv`. Return only after the self-check accepts the shard's terminal artifacts; the orchestrator will merge only shards whose Validator terminal decision is complete.

## Annotation Runner role contract

""" + agent_instructions.rstrip() + "\n"


def _shard_output_contract() -> str:
    return """# Output contract

- Predictions use the current published Skill's `references/output_format.md` and the registered Dataset Validator contract.
- The shard input must not be changed.
- `predictions_absolute`, `validator_report_absolute`, and `execution_receipt_absolute` in `input_manifest.json` are the only semantic-child output files.
- The execution receipt is exact `creator-execution-receipt-v1`: fields `schema_version`, `skill_version`, `attempts`, `terminal_decision`; each attempt fields `attempt`, `validator_exit_code`, `report_path`, `normalized_issues`.
- Do not create schema fields or annotation rules from a parent prompt.
"""


def _expected_from_authorities(root: Path, *, build_id: str, iteration: int, auth: dict[str, Any], shard_size: int) -> tuple[dict[str, Any], dict[str, bytes]]:
    if not isinstance(shard_size, int) or isinstance(shard_size, bool) or shard_size < 1:
        raise ValueError("shard_size must be a positive integer")
    lines = _validation_lines(auth["validation_input"])
    total = len(lines)
    shard_count = math.ceil(total / shard_size)
    files: dict[str, bytes] = {}
    shards: list[dict[str, Any]] = []
    python = str(Path(sys.executable).resolve())
    checker = str(Path(__file__).with_name("validate_validation_shard_output.py").resolve())
    agent_instructions = (Path(__file__).resolve().parents[1] / "agents" / "annotation-runner.md").read_text(encoding="utf-8")
    for ordinal in range(1, shard_count + 1):
        start = (ordinal - 1) * shard_size
        end = min(start + shard_size, total)
        shard_id = f"shard-{ordinal:04d}"
        payload = ("\n".join(lines[start:end]) + "\n").encode("utf-8")
        input_relative = f"{BASE_DIR.format(r=iteration)}/{shard_id}/input.jsonl"
        delegation_id = shard_delegation_id(iteration, ordinal)
        scratch = f"{SCRATCH_ROOT}/{delegation_id}"
        predictions_relative = f"{scratch}/predictions.jsonl"
        report_relative = f"{scratch}/validator_report.json"
        receipt_relative = f"{scratch}/execution_receipt.json"
        handoff_relative = f"{HANDOFF_ROOT.format(r=iteration)}/{shard_id}"
        row = {
            "shard_id": shard_id,
            "start_index": start,
            "end_index_exclusive": end,
            "record_count": end - start,
            "input_relative_path": input_relative,
            "input_sha256": _sha256(payload),
            "handoff_relative_path": handoff_relative,
            "delegation_id": delegation_id,
            "predictions_relative_path": predictions_relative,
            "validator_report_relative_path": report_relative,
            "execution_receipt_relative_path": receipt_relative,
        }
        shards.append(row)
        files[input_relative] = payload
        handoff_manifest = {
            "schema_version": HANDOFF_SCHEMA,
            "build_id": build_id,
            "stage": "validation_execution",
            "role": "annotation_runner",
            "iteration": iteration,
            "shard_id": shard_id,
            "delegation_id": delegation_id,
            "skill_artifact_id": auth["skill_entry"]["artifact_id"],
            "validation_input_artifact_id": auth["input_entry"]["artifact_id"],
            "dataset_validator_artifact_id": auth["validator_entry"]["artifact_id"],
            "skill_absolute": str(auth["skill"]),
            "shard_input_absolute": str(root / input_relative),
            "shard_input_sha256": row["input_sha256"],
            "predictions_absolute": str(root / predictions_relative),
            "validator_report_absolute": str(root / report_relative),
            "execution_receipt_absolute": str(root / receipt_relative),
            "validator_cli": {
                "prefix_argv": [python, "-B", str(auth["harness"]), "--input", str(root / input_relative), "--predictions", str(root / predictions_relative)],
                "attempt_report_directory_absolute": str(root / scratch / "validator_attempts"),
                "attempt_report_name_pattern": "attempt-{index:04d}.json",
                "final_report_absolute": str(root / report_relative),
            },
            "self_check_argv": [python, "-B", checker, "--workspace", str(root), "--shard", shard_id],
        }
        files[f"{handoff_relative}/input_manifest.json"] = _json_bytes(handoff_manifest)
        files[f"{handoff_relative}/TASK.md"] = _shard_task(agent_instructions).encode("utf-8")
        files[f"{handoff_relative}/references/output_contract.md"] = _shard_output_contract().encode("utf-8")
    manifest = {
        "schema_version": FANOUT_SCHEMA,
        "stage": "validation_execution",
        "iteration": iteration,
        "shard_size": shard_size,
        "total_records": total,
        "validation_input_artifact_id": auth["input_entry"]["artifact_id"],
        "skill_artifact_id": auth["skill_entry"]["artifact_id"],
        "dataset_validator_artifact_id": auth["validator_entry"]["artifact_id"],
        "shards": shards,
    }
    files[f"{BASE_DIR.format(r=iteration)}/{FANOUT_NAME}"] = _json_bytes(manifest)
    return manifest, files


def _expected(root: Path, state: dict[str, Any], registry: dict[str, Any], shard_size: int) -> tuple[dict[str, Any], dict[str, bytes]]:
    auth = _authorities(root, state, registry)
    return _expected_from_authorities(
        root, build_id=state["build_id"], iteration=state["iteration"]["current"], auth=auth, shard_size=shard_size,
    )


def prepare_validation_shards(workspace: Path, *, shard_size: int = DEFAULT_SHARD_SIZE) -> dict[str, Any]:
    root = Path(workspace).resolve(strict=True)
    state = load_json(root / "build_state.json")
    report = validate_state(state)
    if not report["valid"]:
        raise ValueError("invalid build state: " + "; ".join(report["errors"]))
    if state.get("status") not in {"active", "paused_for_handoff"}:
        raise ValueError("Validation shards can be prepared only for an active build")
    registry = load_registry(root)
    manifest, files = _expected(root, state, registry, shard_size)
    for relative, payload in sorted(files.items()):
        _write_exact(root / relative, payload)
    return {
        "schema_version": FANOUT_SCHEMA,
        "manifest": f"{BASE_DIR.format(r=manifest['iteration'])}/{FANOUT_NAME}",
        "shard_size": manifest["shard_size"],
        "total_records": manifest["total_records"],
        "shard_count": len(manifest["shards"]),
        "handoffs": [row["handoff_relative_path"] for row in manifest["shards"]],
    }


def load_and_verify_fanout(workspace: Path, state: dict[str, Any] | None = None, registry: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    root = Path(workspace).resolve(strict=True)
    state = state or load_json(root / "build_state.json")
    registry = registry or load_registry(root)
    iteration = state["iteration"]["current"]
    manifest_path = root / BASE_DIR.format(r=iteration) / FANOUT_NAME
    manifest = load_json(manifest_path)
    if not isinstance(manifest, dict) or manifest.get("schema_version") != FANOUT_SCHEMA:
        raise ValueError("validation fanout manifest schema is invalid")
    shard_size = manifest.get("shard_size")
    expected, files = _expected(root, state, registry, shard_size)
    if manifest != expected:
        raise ValueError("validation fanout manifest differs from deterministic regeneration")
    expected_paths = set(files)
    for relative, payload in files.items():
        path = root / relative
        if path.is_symlink() or not path.is_file() or path.read_bytes() != payload:
            raise ValueError(f"validation fanout authority differs from deterministic regeneration: {relative}")
    authority_root = root / BASE_DIR.format(r=iteration)
    actual_inputs = {path.relative_to(root).as_posix() for path in authority_root.rglob("*") if path.is_file()}
    expected_authority = {path for path in expected_paths if path.startswith(BASE_DIR.format(r=iteration) + "/")}
    if actual_inputs != expected_authority:
        raise ValueError("validation shard input authority tree contains unexpected or missing files")
    return manifest, {"root": root, **_authorities(root, state, registry)}


def load_and_verify_fanout_for_iteration(workspace: Path, state: dict[str, Any], registry: dict[str, Any], iteration: int) -> tuple[dict[str, Any], dict[str, Any]]:
    root = Path(workspace).resolve(strict=True)
    manifest_path = root / BASE_DIR.format(r=iteration) / FANOUT_NAME
    manifest = load_json(manifest_path)
    if not isinstance(manifest, dict) or manifest.get("schema_version") != FANOUT_SCHEMA:
        raise ValueError(f"v{iteration} validation fanout manifest schema is invalid")
    auth = _authorities_for_iteration(root, registry, iteration)
    expected, files = _expected_from_authorities(
        root, build_id=state["build_id"], iteration=iteration, auth=auth, shard_size=manifest.get("shard_size"),
    )
    if manifest != expected:
        raise ValueError(f"v{iteration} validation fanout differs from deterministic regeneration")
    for relative, payload in files.items():
        path = root / relative
        if path.is_symlink() or not path.is_file() or path.read_bytes() != payload:
            raise ValueError(f"v{iteration} validation fanout authority differs from deterministic regeneration: {relative}")
    authority_root = root / BASE_DIR.format(r=iteration)
    actual_inputs = {path.relative_to(root).as_posix() for path in authority_root.rglob("*") if path.is_file()}
    expected_authority = {path for path in files if path.startswith(BASE_DIR.format(r=iteration) + "/")}
    if actual_inputs != expected_authority:
        raise ValueError(f"v{iteration} validation shard authority tree has drift")
    return manifest, {"root": root, **auth}


def _validate_shard_against(root: Path, manifest: dict[str, Any], auth: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    shard_id = row.get("shard_id")
    errors: list[str] = []
    input_path = root / row["input_relative_path"]
    predictions = root / row["predictions_relative_path"]
    report_path = root / row["validator_report_relative_path"]
    receipt_path = root / row["execution_receipt_relative_path"]
    for path, label in ((predictions, "predictions"), (report_path, "validator report"), (receipt_path, "execution receipt")):
        if path.is_symlink() or not path.is_file(): errors.append(f"{label} is missing or not a regular file")
    if errors:
        return {**make_report(errors, []), "shard_id": shard_id, "validator_passed": False, "validator_exit_code": None, "terminal_decision": None, "counts": None}
    try:
        pred_lines = predictions.read_text(encoding="utf-8").splitlines()
        if len(pred_lines) != row["record_count"]: errors.append("prediction row count differs from shard record_count")
        for index, line in enumerate(pred_lines):
            if not line or not isinstance(json.loads(line), dict): errors.append(f"prediction row {index} is not one JSON object")
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        errors.append(f"predictions cannot be parsed: {exc}")
    expected_report, exit_code = run_plugin_validation(auth["plugin"], input_path, predictions)
    submitted_report = load_json(report_path)
    if submitted_report != expected_report: errors.append("shard Validator report differs from independent Harness replay")
    receipt = load_json(receipt_path)
    errors.extend(validate_execution_receipt(receipt, workspace=root, expected_skill_version=f"v{manifest['iteration']}"))
    terminal = receipt.get("terminal_decision") if isinstance(receipt, dict) else None
    attempts = receipt.get("attempts") if isinstance(receipt, dict) else None
    if isinstance(attempts, list) and attempts and attempts[-1].get("report_path") != row["validator_report_relative_path"]:
        errors.append("shard Execution Receipt final attempt must reference the shard terminal Validator report")
    if exit_code == 0 and terminal != "complete": errors.append("Validator exit 0 requires terminal_decision=complete")
    if exit_code == 1 and terminal != "no_progress": errors.append("Validator exit 1 may return only deterministic no_progress")
    if exit_code == 2 and terminal != "fatal": errors.append("Validator exit 2 requires terminal_decision=fatal")
    return {
        **make_report(errors, []), "shard_id": shard_id,
        "validator_passed": not errors and exit_code == 0 and terminal == "complete",
        "validator_exit_code": exit_code, "terminal_decision": terminal,
        "counts": expected_report.get("counts") if isinstance(expected_report, dict) else None,
    }


def validate_shard_output(workspace: Path, shard_id: str, *, state: dict[str, Any] | None = None, registry: dict[str, Any] | None = None) -> dict[str, Any]:
    root = Path(workspace).resolve(strict=True)
    state = state or load_json(root / "build_state.json")
    registry = registry or load_registry(root)
    try:
        manifest, auth = load_and_verify_fanout(root, state, registry)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {**make_report([str(exc)], []), "shard_id": shard_id, "validator_passed": False, "terminal_decision": None}
    row = next((item for item in manifest["shards"] if item.get("shard_id") == shard_id), None)
    if not isinstance(row, dict) or set(row) != SHARD_FIELDS:
        return {**make_report(["unknown or malformed shard_id"], []), "shard_id": shard_id, "validator_passed": False, "terminal_decision": None}
    return _validate_shard_against(root, manifest, auth, row)


def validation_terminal_status(workspace: Path, state: dict[str, Any], registry: dict[str, Any], *, iteration: int | None = None) -> dict[str, Any]:
    root = Path(workspace).resolve(strict=True)
    target_iteration = state["iteration"]["current"] if iteration is None else iteration
    try:
        manifest, auth = load_and_verify_fanout_for_iteration(root, state, registry, target_iteration)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        return {**make_report([str(exc)], []), "status": "invalid", "checks": []}
    checks = [_validate_shard_against(root, manifest, auth, row) for row in manifest["shards"]]
    invalid = [item for item in checks if item.get("terminal_decision") is not None and not item.get("valid")]
    if invalid:
        return {
            **make_report([f"{item['shard_id']}: " + "; ".join(item["errors"]) for item in invalid], []),
            "status": "invalid", "checks": checks,
        }
    if any(item.get("terminal_decision") == "fatal" and item.get("valid") for item in checks): status = "fatal"
    elif any(item.get("terminal_decision") == "no_progress" and item.get("valid") for item in checks): status = "no_progress"
    elif all(item.get("validator_passed") for item in checks): status = "complete"
    else: status = "in_progress"
    return {**make_report([], []), "status": status, "checks": checks, "manifest": manifest, "auth": auth}


def _collection_values(workspace: Path, state: dict[str, Any], registry: dict[str, Any]) -> tuple[dict[str, Any], bytes, dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    root = Path(workspace).resolve(strict=True)
    terminal = validation_terminal_status(root, state, registry)
    if not terminal["valid"]: raise ValueError("Validation shard status is invalid: " + "; ".join(terminal["errors"]))
    if terminal["status"] != "complete": raise ValueError(f"Validation shards are not complete: {terminal['status']}")
    manifest = terminal["manifest"]; checks = terminal["checks"]
    merged_parts: list[bytes] = []
    total_counts = {"expected_records": 0, "parsed_records": 0, "valid_records": 0}
    receipt_rows: list[dict[str, Any]] = []
    for row, check in zip(manifest["shards"], checks):
        predictions = root / row["predictions_relative_path"]
        payload = predictions.read_bytes()
        if payload and not payload.endswith(b"\n"):
            payload += b"\n"
        merged_parts.append(payload)
        counts = check.get("counts") if isinstance(check.get("counts"), dict) else {}
        for key in total_counts:
            value = counts.get(key)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"shard {row['shard_id']} Validator counts are invalid")
            total_counts[key] += value
        receipt_rows.append({
            "shard_id": row["shard_id"], "start_index": row["start_index"], "end_index_exclusive": row["end_index_exclusive"], "record_count": row["record_count"],
            "predictions_path": row["predictions_relative_path"], "validator_report_path": row["validator_report_relative_path"], "execution_receipt_path": row["execution_receipt_relative_path"],
        })
    merged = b"".join(merged_parts)
    merged_lines = merged.decode("utf-8").splitlines()
    if len(merged_lines) != manifest["total_records"]:
        raise ValueError("merged prediction row count differs from Validation total_records")
    if total_counts != {"expected_records": manifest["total_records"], "parsed_records": manifest["total_records"], "valid_records": manifest["total_records"]}:
        raise ValueError("aggregate shard Validator counts do not close over the Validation population")
    aggregate_report = {"schema_version": "creator-validator-report-v1", "valid": True, "fatal": False, "counts": total_counts, "issues": []}
    fanout_relative = f"{BASE_DIR.format(r=manifest['iteration'])}/{FANOUT_NAME}"
    aggregate_receipt = build_sharded_execution_receipt(
        f"v{manifest['iteration']}", shard_size=manifest["shard_size"], total_records=manifest["total_records"],
        fanout_manifest_path=fanout_relative, shards=receipt_rows,
    )
    return manifest, merged, aggregate_report, aggregate_receipt, checks


def collect_validation_shards(workspace: Path) -> dict[str, Any]:
    root = Path(workspace).resolve(strict=True)
    state = load_json(root / "build_state.json"); registry = load_registry(root)
    terminal = validation_terminal_status(root, state, registry)
    if not terminal["valid"]: return {**terminal, "stage_result": None}
    iteration = state["iteration"]["current"]
    if terminal["status"] in {"no_progress", "fatal"}:
        prior_valid = state["iteration"].get("best_version") is not None
        completed = terminal["status"] == "no_progress" and prior_valid
        result_relative = f"results/validation_execution-v{iteration}-result.json"
        result = {
            "schema_version": "creator-stage-result-v1", "stage": "validation_execution", "role": "orchestrator",
            "status": "completed" if completed else "blocked", "checks": [], "unresolved_questions": [],
            "artifacts": [], "next_stage": "finalize" if completed else None,
        }
        if not completed: result["reason"] = f"Validation shard terminal decision: {terminal['status']}"
        _write_exact(root / result_relative, _json_bytes(result))
        return {**make_report([], []), "stage_result": result_relative, "terminal_status": terminal["status"], "shard_count": len(terminal["checks"])}
    if terminal["status"] != "complete":
        return {**make_report(["Validation shards are still in progress"], []), "stage_result": None, "terminal_status": terminal["status"]}
    try:
        manifest, merged, aggregate_report, aggregate_receipt, checks = _collection_values(root, state, registry)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        return {**make_report([str(exc)], []), "stage_result": None}
    iteration = manifest["iteration"]
    outputs = {
        f"iterations/v{iteration}/run/predictions.jsonl": merged,
        f"iterations/v{iteration}/run/validator_report.json": _json_bytes(aggregate_report),
        f"iterations/v{iteration}/run/execution_receipt.json": _json_bytes(aggregate_receipt),
    }
    for relative, payload in outputs.items(): _write_exact(root / relative, payload)
    result_relative = f"results/validation_execution-v{iteration}-result.json"
    result = {
        "schema_version": "creator-stage-result-v1", "stage": "validation_execution", "role": "orchestrator",
        "status": "completed", "checks": [], "unresolved_questions": [],
        "artifacts": [
            {"kind": "predictions", "path": f"iterations/v{iteration}/run/predictions.jsonl"},
            {"kind": "validator_report", "path": f"iterations/v{iteration}/run/validator_report.json"},
            {"kind": "execution_receipt", "path": f"iterations/v{iteration}/run/execution_receipt.json"},
        ],
        "next_stage": "validation_evaluation",
    }
    _write_exact(root / result_relative, _json_bytes(result))
    return {**make_report([], []), "stage_result": result_relative, "shard_count": len(checks), "total_records": manifest["total_records"]}


def validate_collected_outputs(workspace: Path, state: dict[str, Any], registry: dict[str, Any], *, predictions: Path, validator_report: Path, execution_receipt: Path) -> dict[str, Any]:
    try:
        manifest, expected_predictions, expected_report, expected_receipt, checks = _collection_values(workspace, state, registry)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        return {**make_report([str(exc)], []), "counts": None, "shard_count": 0}
    errors: list[str] = []
    if predictions.read_bytes() != expected_predictions: errors.append("merged Predictions differ from deterministic shard concatenation")
    if load_json(validator_report) != expected_report: errors.append("aggregate Validator report differs from independently verified shard reports")
    if load_json(execution_receipt) != expected_receipt: errors.append("aggregate Execution Receipt differs from deterministic shard collection")
    return {**make_report(errors, []), "counts": expected_report["counts"], "shard_count": len(checks), "total_records": manifest["total_records"]}


def replay_registered_sharded_version(workspace: Path, state: dict[str, Any], registry: dict[str, Any], *, iteration: int, predictions: Path, validator_report: Path, execution_receipt: Path) -> dict[str, Any]:
    root = Path(workspace).resolve(strict=True)
    terminal = validation_terminal_status(root, state, registry, iteration=iteration)
    if not terminal["valid"] or terminal["status"] != "complete":
        detail = "; ".join(terminal.get("errors", []))
        raise ValueError(f"v{iteration} Validation shard replay is not complete: {terminal.get('status')}" + (f"; {detail}" if detail else ""))
    manifest = terminal["manifest"]; checks = terminal["checks"]
    merged_parts: list[bytes] = []
    counts = {"expected_records": 0, "parsed_records": 0, "valid_records": 0}
    receipt_rows: list[dict[str, Any]] = []
    for row, check in zip(manifest["shards"], checks):
        payload = (root / row["predictions_relative_path"]).read_bytes()
        if payload and not payload.endswith(b"\n"): payload += b"\n"
        merged_parts.append(payload)
        for key in counts: counts[key] += check["counts"][key]
        receipt_rows.append({
            "shard_id": row["shard_id"], "start_index": row["start_index"], "end_index_exclusive": row["end_index_exclusive"], "record_count": row["record_count"],
            "predictions_path": row["predictions_relative_path"], "validator_report_path": row["validator_report_relative_path"], "execution_receipt_path": row["execution_receipt_relative_path"],
        })
    expected_predictions = b"".join(merged_parts)
    expected_report = {"schema_version": "creator-validator-report-v1", "valid": True, "fatal": False, "counts": counts, "issues": []}
    expected_receipt = build_sharded_execution_receipt(
        f"v{iteration}", shard_size=manifest["shard_size"], total_records=manifest["total_records"],
        fanout_manifest_path=f"{BASE_DIR.format(r=iteration)}/{FANOUT_NAME}", shards=receipt_rows,
    )
    errors: list[str] = []
    if predictions.read_bytes() != expected_predictions: errors.append("merged Predictions differ from shard replay")
    if load_json(validator_report) != expected_report: errors.append("aggregate Validator report differs from shard replay")
    if load_json(execution_receipt) != expected_receipt: errors.append("aggregate Execution Receipt differs from shard replay")
    if errors: raise ValueError("; ".join(errors))
    return {"counts": counts, "shard_count": len(checks), "total_records": manifest["total_records"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser("prepare"); prepare.add_argument("--shard-size", type=int, default=DEFAULT_SHARD_SIZE)
    collect = sub.add_parser("collect")
    check = sub.add_parser("check-shard"); check.add_argument("--shard", required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare": value = prepare_validation_shards(args.workspace, shard_size=args.shard_size)
        elif args.command == "collect": value = collect_validation_shards(args.workspace)
        else: value = validate_shard_output(args.workspace, args.shard)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        print(f"validation sharding failed: {exc}", file=sys.stderr); return 1
    print(json.dumps(value, ensure_ascii=False, indent=2))
    return 0 if value.get("valid", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
