"""Fixed entry point that initializes a Creator Formal Run workspace.

Run initialization is intentionally lightweight: before any Run file is
created it only requires a fresh target workspace plus five absolute, existing,
non-symlink source files (Task Contract, Validator, Evaluator, Training and
Validation).  Creator ZIP/release SHA verification is not a Run prerequisite.

Only after every precheck passes does initialization publish the target
workspace and bind it with ``creator-run-request-v5``.  This is a single-writer
application-level initialization boundary; it does not claim an OS-level
cross-file atomic transaction.  If initialization crashes midway, any partial
workspace counts as existing, so every subsequent initialize fails closed —
the scene is never deleted or auto-recovered.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from .annotation_common import atomic_dump_json, configure_utf8_stdio, load_json, utc_now
except ImportError:  # pragma: no cover
    from annotation_common import atomic_dump_json, configure_utf8_stdio, load_json, utc_now  # type: ignore

SOURCE_FIELDS = ("task_contract", "validator", "evaluator", "training", "validation")


class InitializationError(ValueError):
    """Run initialization refused before or during workspace publication."""


def _precheck_sources(sources: dict[str, str]) -> None:
    if set(sources) != set(SOURCE_FIELDS):
        raise InitializationError(f"run sources must contain exactly {sorted(SOURCE_FIELDS)}")
    for field in SOURCE_FIELDS:
        raw = sources[field]
        path = Path(raw)
        if not path.is_absolute():
            raise InitializationError(f"source {field} must be an absolute path: {raw}")
        if path.is_symlink() or not path.is_file():
            raise InitializationError(f"source {field} must be an existing non-symlink regular file: {raw}")


def preflight(workspace: Path, build_id: str, sources: dict[str, str]) -> None:
    """Verify a fresh workspace and the five source paths without writing."""
    workspace = Path(workspace)
    if workspace.exists() or workspace.is_symlink():
        raise InitializationError(
            f"target workspace already exists; initialize never deletes, overwrites or resumes: {workspace}"
        )
    if not isinstance(build_id, str) or not build_id.strip():
        raise InitializationError("build_id must be a non-empty string")
    _precheck_sources(sources)


def initialize_run(
    workspace: Path,
    build_id: str,
    *,
    task_contract: str,
    validator: str,
    evaluator: str,
    training: str,
    validation: str,
) -> dict[str, Any]:
    """Preflight, then publish the workspace bound by creator-run-request-v5."""
    try:
        from .register_datasets import register_datasets
        from .run_request_authority import CREATOR_IDENTITY, REGISTRY_KIND_FOR_SOURCE, SNAPSHOT_RELATIVES, build_run_request, validate_run_request_bindings
        from .build_state import ROLE_BY_STAGE, advance as advance_stage, initialize as initialize_state
        from .artifact_registry import load_registry
    except ImportError:  # pragma: no cover - direct-script execution
        from register_datasets import register_datasets
        from run_request_authority import CREATOR_IDENTITY, REGISTRY_KIND_FOR_SOURCE, SNAPSHOT_RELATIVES, build_run_request, validate_run_request_bindings
        from build_state import ROLE_BY_STAGE, advance as advance_stage, initialize as initialize_state
        from artifact_registry import load_registry

    sources = {
        "task_contract": task_contract,
        "validator": validator,
        "evaluator": evaluator,
        "training": training,
        "validation": validation,
    }
    # Workspace/source checks run BEFORE any probe.  Preflight is read-only.
    preflight(workspace, build_id, sources)

    # Single-writer application-level initialization boundary.  From here on a
    # crash may leave a partial workspace; every later initialize fails closed.
    workspace = Path(workspace)
    if workspace.exists() or workspace.is_symlink():
        raise InitializationError(f"target workspace appeared during initialization: {workspace}")
    workspace.mkdir(parents=True)
    for relative in ("inputs", "handoffs", "diagnostics", "skills", "reports", "results"):
        (workspace / relative).mkdir()
    (workspace / "execution" / "subagent_scratch").mkdir(parents=True)

    # Fixed byte-copy snapshots become the run-local five-input authority.
    import shutil

    snapshot_inputs: dict[str, str] = {}
    for field in ("task_contract", "validator", "evaluator", "training", "validation"):
        relative = SNAPSHOT_RELATIVES[field]
        destination = workspace / relative
        origin = Path(sources[field]).resolve(strict=True)
        shutil.copyfile(origin, destination)
        # One-time byte binding at initialization.  Later stages trust only the
        # run-local snapshot and never re-open the original source path.
        if origin.read_bytes() != destination.read_bytes():
            raise InitializationError(f"source {field} snapshot copy failed exact byte verification")
        snapshot_inputs[field] = relative

    registration = register_datasets(
        workspace / SNAPSHOT_RELATIVES["training"],
        workspace / SNAPSHOT_RELATIVES["validation"],
        validator=workspace / SNAPSHOT_RELATIVES["validator"],
        evaluator=workspace / SNAPSHOT_RELATIVES["evaluator"],
        task_contract=workspace / SNAPSHOT_RELATIVES["task_contract"],
    )
    # Round 4.3.3.2: register_datasets() absolute run-local paths are kept
    # verbatim; the binding gate resolves and compares them.
    atomic_dump_json(workspace / "registration.json", registration)

    run_request = build_run_request(
        build_id=build_id,
        mode="create",
        created_at=utc_now(),
        creator_identity=CREATOR_IDENTITY,
        source_inputs={field: str(Path(sources[field]).resolve()) for field in sources},
        snapshot_inputs=snapshot_inputs,
    )
    atomic_dump_json(workspace / "run_request.json", run_request)

    # Build State + Registry through the internal initializer (the public CLI
    # path was retired in Round 4.3.3.1), then drive the Inventory Stage to a
    # real Gate admission so the Run lands paused at mechanical_setup.
    # Round 4.3.3.2: no manual pre-registration.  The Inventory Gate validates
    # against a read-only projected Registry (built inside the gate from the
    # submitted descriptors) and advance() performs the single real
    # registration afterwards.
    initialize_state(workspace, build_id)
    role = ROLE_BY_STAGE["inventory"]
    descriptors = [{"kind": "dataset_registration", "path": "registration.json"}]
    for field in ("task_contract", "validator", "evaluator"):
        descriptors.append({"kind": REGISTRY_KIND_FOR_SOURCE[field], "path": SNAPSHOT_RELATIVES[field]})

    artifacts = [{"kind": d["kind"], "path": d["path"]} for d in descriptors]
    inventory_result = {
        "schema_version": "creator-stage-result-v1",
        "stage": "inventory",
        "role": role,
        "status": "completed",
        "checks": [],
        "unresolved_questions": [],
        "artifacts": artifacts,
        "next_stage": "mechanical_setup",
    }
    result_relative = "results/inventory-v0-result.json"
    atomic_dump_json(workspace / result_relative, inventory_result)
    advance_stage(workspace, workspace / result_relative)

    state_after = load_json(workspace / "build_state.json")
    registry_after = load_registry(workspace)
    expected_kinds = {"dataset_registration", REGISTRY_KIND_FOR_SOURCE["task_contract"], REGISTRY_KIND_FOR_SOURCE["validator"], REGISTRY_KIND_FOR_SOURCE["evaluator"]}
    if set(state_after.get("artifacts") or {}) != expected_kinds:
        raise InitializationError(f"Inventory must register exactly {sorted(expected_kinds)}, got {sorted(state_after.get('artifacts') or {})}")
    completed_inventory = next((c for c in state_after.get("completed_stages", []) if c.get("stage") == "inventory"), None)
    if completed_inventory is None or len(completed_inventory.get("artifact_ids") or []) != 4:
        raise InitializationError("completed_stages[inventory].artifact_ids must contain exactly four Artifact IDs")

    binding_errors = validate_run_request_bindings(workspace, state_after, registry_after)
    if binding_errors:
        raise InitializationError("post-initialization binding verification failed: " + "; ".join(binding_errors))
    return {
        "workspace": str(workspace),
        "run_request": run_request,
        "registration": registration,
        "state": state_after,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--build-id", required=True)
    parser.add_argument("--task-contract", type=Path, required=True)
    parser.add_argument("--validator", type=Path, required=True)
    parser.add_argument("--evaluator", type=Path, required=True)
    parser.add_argument("--training", type=Path, required=True)
    parser.add_argument("--validation", type=Path, required=True)
    args = parser.parse_args()
    configure_utf8_stdio()
    try:
        result = initialize_run(
            args.workspace,
            args.build_id,
            task_contract=str(args.task_contract),
            validator=str(args.validator),
            evaluator=str(args.evaluator),
            training=str(args.training),
            validation=str(args.validation),
        )
    except (InitializationError, OSError, ValueError) as exc:
        parser.exit(2, f"initialize-run failed: {exc}\n")
    print(json.dumps({"workspace": result["workspace"], "build_id": result["run_request"]["build_id"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
