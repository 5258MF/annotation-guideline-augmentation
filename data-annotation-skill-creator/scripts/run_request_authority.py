"""Lightweight creator-run-request-v5 authority.

The Run Request permanently binds a Run to its run-local five-input snapshots.
The original user paths are retained only as historical source references;
after initialization they are never re-opened or byte-compared again.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    from .annotation_common import atomic_dump_json, load_json
    from .semantic_stage_contract import SCHEMA_RUN_REQUEST
except ImportError:  # pragma: no cover
    from annotation_common import atomic_dump_json, load_json  # type: ignore
    from semantic_stage_contract import SCHEMA_RUN_REQUEST

RUN_REQUEST_SCHEMA = SCHEMA_RUN_REQUEST
CREATOR_IDENTITY = "data-annotation-skill-creator-v4"
RUN_REQUEST_FIELDS = {
    "schema_version",
    "build_id",
    "mode",
    "created_at",
    "creator_identity",
    "source_inputs",
    "snapshot_inputs",
}
SOURCE_INPUT_FIELDS = ("task_contract", "validator", "evaluator", "training", "validation")
SNAPSHOT_RELATIVES = {
    "task_contract": "inputs/dataset_task_contract.json",
    "validator": "inputs/dataset_validator.py",
    "evaluator": "inputs/dataset_evaluator.py",
    "training": "inputs/training.jsonl",
    "validation": "inputs/validation.jsonl",
}
REGISTRY_KIND_FOR_SOURCE = {
    "task_contract": "dataset_task_contract",
    "validator": "dataset_validator",
    "evaluator": "dataset_evaluator",
}


def build_run_request(
    *,
    build_id: str,
    mode: str,
    created_at: str,
    creator_identity: str = CREATOR_IDENTITY,
    source_inputs: dict[str, str],
    snapshot_inputs: dict[str, str],
) -> dict[str, Any]:
    request = {
        "schema_version": RUN_REQUEST_SCHEMA,
        "build_id": build_id,
        "mode": mode,
        "created_at": created_at,
        "creator_identity": creator_identity,
        "source_inputs": dict(source_inputs),
        "snapshot_inputs": dict(snapshot_inputs),
    }
    errors = validate_run_request_schema(request)
    if errors:
        raise ValueError(f"invalid {RUN_REQUEST_SCHEMA}: " + "; ".join(errors))
    return request


def validate_run_request_schema(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return ["run request must be a JSON object"]
    errors: list[str] = []
    if set(value) != RUN_REQUEST_FIELDS:
        errors.append("run request has an invalid exact field set")
    if value.get("schema_version") != RUN_REQUEST_SCHEMA:
        errors.append(f"run request schema_version must be {RUN_REQUEST_SCHEMA!r}")
    for field in ("build_id", "mode", "created_at", "creator_identity"):
        if not isinstance(value.get(field), str) or not value[field].strip():
            errors.append(f"run request {field} must be a non-empty string")
    if value.get("creator_identity") != CREATOR_IDENTITY:
        errors.append(f"run request creator_identity must be {CREATOR_IDENTITY!r}")
    for field in ("source_inputs", "snapshot_inputs"):
        if not isinstance(value.get(field), dict):
            errors.append(f"run request {field} must be an object")
    # Round 4.3.3.3 §4.2: mode is frozen to create.
    if value.get("mode") != "create":
        errors.append("run request mode must be 'create'")
    if isinstance(value.get("source_inputs"), dict) and set(value["source_inputs"]) != set(SOURCE_INPUT_FIELDS):
        errors.append("run request source_inputs must contain exactly the five original inputs")
    if isinstance(value.get("snapshot_inputs"), dict) and set(value["snapshot_inputs"]) != set(SOURCE_INPUT_FIELDS):
        errors.append("run request snapshot_inputs must contain exactly the five snapshots")
    return errors


def _regular(path: Path) -> bool:
    try:
        return not path.is_symlink() and path.is_file()
    except OSError:
        return False


def validate_run_request_bindings(root: Path, state: dict[str, Any] | None = None, registry: dict[str, Any] | None = None) -> list[str]:
    """Re-verify the persistent binding authority against live workspace facts."""
    root = Path(root)
    request_path = root / "run_request.json"
    errors: list[str] = []
    if not _regular(request_path):
        return ["run_request.json must be a regular non-symlink file"]
    try:
        request = load_json(request_path)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return [f"run_request.json unreadable: {exc}"]
    errors.extend(validate_run_request_schema(request))
    if errors:
        return errors
    if state is not None and state.get("build_id") != request.get("build_id"):
        errors.append("Build State build_id differs from run_request.build_id")

    snapshots = request.get("snapshot_inputs") or {}
    snapshot_paths: dict[str, Path] = {}
    resolved_root = root.resolve(strict=True)
    for field in SOURCE_INPUT_FIELDS:
        relative = snapshots.get(field)
        path = root / str(relative) if isinstance(relative, str) else None
        if path is None or not _regular(path):
            errors.append(f"snapshot input {field} must be a regular non-symlink file")
        else:
            snapshot_paths[field] = path

    def _same_file(candidate: Any, expected: Path | None) -> bool:
        if not isinstance(candidate, str) or expected is None:
            return False
        try:
            return Path(candidate).resolve(strict=True) == expected.resolve(strict=True)
        except (OSError, ValueError):
            return False

    registration_path = root / "registration.json"
    registration: Any = None
    if not _regular(registration_path):
        errors.append("registration.json must be a regular non-symlink file")
    else:
        try:
            registration = load_json(registration_path)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            errors.append(f"registration.json unreadable: {exc}")
    if isinstance(registration, dict):
        # Round 4.3.3.2: register_datasets() keeps absolute run-local paths;
        # the binding gate resolves them and requires exact equality with the
        # declared workspace snapshots.
        inputs = registration.get("inputs") if isinstance(registration.get("inputs"), dict) else {}
        registered_paths = {name: item.get("path") for name, item in inputs.items() if isinstance(item, dict)}
        expected_registered = {
            "dataset_task_contract": snapshot_paths.get("task_contract"),
            "dataset_validator": snapshot_paths.get("validator"),
            "dataset_evaluator": snapshot_paths.get("evaluator"),
        }
        for name, expected in expected_registered.items():
            if not _same_file(registered_paths.get(name), expected):
                errors.append(f"registration.inputs.{name} must resolve to the declared run-local snapshot")
        partitions = registration.get("partitions") if isinstance(registration.get("partitions"), dict) else {}
        for partition in ("training", "validation"):
            item = partitions.get(partition)
            expected = snapshot_paths.get(partition)
            if not isinstance(item, dict) or not _same_file(item.get("path"), expected):
                errors.append(f"registration.partitions.{partition} must resolve to the declared run-local snapshot")

    if registry is None:
        registry_path = root / "artifact_registry.json"
        if not _regular(registry_path):
            errors.append("artifact_registry.json must be a regular non-symlink file")
            registry = None
        else:
            try:
                registry = load_json(registry_path)
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                errors.append(f"artifact_registry.json unreadable: {exc}")
                registry = None
    if isinstance(registry, dict):
        artifacts = registry.get("artifacts") if isinstance(registry.get("artifacts"), list) else []
        by_kind: dict[str, list[dict[str, Any]]] = {}
        for item in artifacts:
            if isinstance(item, dict) and isinstance(item.get("artifact_type"), str):
                by_kind.setdefault(item["artifact_type"], []).append(item)
        expected_authority = {
            "dataset_registration": registration_path,
            "dataset_task_contract": snapshot_paths.get("task_contract"),
            "dataset_validator": snapshot_paths.get("validator"),
            "dataset_evaluator": snapshot_paths.get("evaluator"),
        }
        for kind, expected_path in expected_authority.items():
            entries = by_kind.get(kind, [])
            if len(entries) != 1:
                errors.append(f"Registry must declare exactly one {kind} authority")
                continue
            entry = entries[0]
            if entry.get("producer_stage") != "inventory":
                errors.append(f"Registry {kind} authority must be produced by inventory")
            if not _same_file(entry.get("path"), expected_path) and not (isinstance(entry.get("path"), str) and expected_path is not None and (root / entry["path"]).resolve() == Path(expected_path).resolve()):
                errors.append(f"Registry {kind} authority must resolve to its declared authority file")

    # Original source paths are provenance only after initialization.  The
    # run-local snapshots are the sole byte authority for all later stages and
    # Query executions, so we deliberately do not re-open the originals here.
    sources = request.get("source_inputs") or {}
    for field in SOURCE_INPUT_FIELDS:
        raw = sources.get(field)
        if not isinstance(raw, str) or not raw.strip():
            errors.append(f"source_inputs.{field} must stay a non-empty absolute path string")
            continue
        if not Path(raw).is_absolute():
            errors.append(f"source_inputs.{field} must stay absolute")

    return errors
