"""Round 4.3.3.3 ordinary semantic-stage contract (acyclic).

Unique owner of:

    frozen protocol schema constants (all consumers import, never hardcode)
    ordinary stage output path declarations
    Stage Result path template
    output_contract.md rendering
    execution_context shape
    multi-query (Query v3) access contract
    Validator repair contract

Audit geometry, subject regeneration, packet/child bytes and symlink
authority belong ONLY to scripts/audit_delegation_authority.py.

Imports are restricted to layers strictly below this module; it MUST NOT
import stage_validators or create_stage_handoff.
"""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
from typing import Any

try:
    from .artifact_registry import allowed_outputs
except ImportError:  # pragma: no cover - direct-script execution
    from artifact_registry import allowed_outputs


# ---------------------------------------------------------------------------
# Frozen schema versions
# ---------------------------------------------------------------------------

SCHEMA_RUN_REQUEST = "creator-run-request-v5"
SCHEMA_HANDOFF = "creator-stage-handoff-v8"


# ---------------------------------------------------------------------------
# Fixed ordinary-stage output paths (Round 4.3.3.3 §3.5)
# ---------------------------------------------------------------------------

# kind -> path template; {r} = the stage's base iteration.
STAGE_OUTPUT_PATHS: dict[str, dict[str, str]] = {
    "rule_induction": {
        "induction_dossier": "iterations/v{r}/induction/induction_dossier.json",
        "rule_candidates": "iterations/v{r}/induction/rule_candidates.json",
    },
    "validation_execution": {
        "predictions": "iterations/v{r}/run/predictions.jsonl",
        "validator_report": "iterations/v{r}/run/validator_report.json",
        "execution_receipt": "iterations/v{r}/run/execution_receipt.json",
    },
    "semantic_error_analysis": {
        "error_report": "iterations/v{r}/analysis/error_report.json",
    },
    "revision_induction": {
        "revision_dossier": "iterations/v{r}/revision/revision_dossier.json",
        "revision_candidates": "iterations/v{r}/revision/revision_candidates.json",
    },
}

VALIDATOR_ATTEMPTS_DIR = "iterations/v{r}/run/validator_attempts"
VALIDATOR_ATTEMPT_PATTERN = "attempt-{index:04d}.json"
VALIDATOR_FINAL_REPORT = "iterations/v{r}/run/validator_report.json"

QUERY_REQUESTS_DIR = "queries/requests"
QUERY_RESULTS_DIR = "queries/results"
QUERY_REQUEST_PATTERN = "query-{index:04d}.json"
QUERY_RESULT_PATTERN = "query-{index:04d}-result.json"


def stage_output_paths(stage: str, iteration: int) -> dict[str, str]:
    """Resolve the fixed output paths for a stage at its base iteration."""
    if stage not in STAGE_OUTPUT_PATHS:
        return {}
    return {kind: template.format(r=iteration) for kind, template in STAGE_OUTPUT_PATHS[stage].items()}


def stage_output_kinds(stage: str, role: str | None) -> set[str]:
    """The legal output artifact kinds for a stage/role, from Registry policy."""
    return allowed_outputs(stage, role)


def stage_result_path(stage: str, iteration: int) -> str:
    return f"results/{stage}-v{iteration}-result.json"


def validator_attempt_path(iteration: int, index: int) -> str:
    return f"{VALIDATOR_ATTEMPTS_DIR.format(r=iteration)}/{VALIDATOR_ATTEMPT_PATTERN.format(index=index)}"


# ---------------------------------------------------------------------------
# output_contract.md rendering (Round 4.3.3.3 §3.5)
# ---------------------------------------------------------------------------

def render_output_contract(
    *,
    result_contract: dict[str, Any] | None,
    artifact_outputs: dict[str, str],
    stage: str,
    iteration: int,
    schema_lines: list[str] | None = None,
) -> str:
    """The ONLY generator of references/output_contract.md.

    Its inputs are exactly the input_manifest result_contract, the fixed
    artifact output declarations and Creator-owned schema constants; it never
    adds new semantic requirements and never invents paths.
    """
    contract = dict(result_contract or {})
    lines: list[str] = [
        "# Output contract",
        "",
        f"- stage: {stage}",
        f"- iteration: v{iteration}",
        "## Result contract",
        "",
    ]
    if contract:
        for key in sorted(contract):
            lines.append(f"- `{key}`: {json.dumps(contract[key], ensure_ascii=False)}")
        lines.append("")
    else:
        lines.append("(no result contract was supplied)")
        lines.append("")
    lines.append("## Registered output artifacts")
    lines.append("")
    for kind in sorted(artifact_outputs):
        lines.append(f"- `{kind}` -> `{artifact_outputs[kind]}`")
    lines.append("")
    if schema_lines:
        lines.append("## Exact semantic schemas")
        lines.append("")
        lines.extend(schema_lines)
        lines.append("")
    lines.append("Outputs are written through the Stage Result descriptor; the")
    lines.append("Artifact Registry records exactly these paths.")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# execution_context (Round 4.3.3.3 §3.2 / Round 4.3.3.3.1 §6-2)
# ---------------------------------------------------------------------------

EXECUTION_CONTEXT_FIELDS = (
    "workspace_absolute",
    "handoff_directory_absolute",
    "scratch_directory_absolute",
    "delegation_id",
    "query_cli",
    "validator_cli",
)

# Round 4.3.3.3.1 §6-2 frozen nested exact schemas.  These are the ONLY legal
# shapes; ``null`` means "this role has no such CLI".  No extra fields.
QUERY_CLI_CONTRACT_FIELDS = {
    "prefix_argv",
    "request_directory_absolute",
    "result_directory_absolute",
    "request_name_pattern",
    "result_name_pattern",
}
VALIDATOR_CLI_CONTRACT_FIELDS = {
    "prefix_argv",
    "report_directory_absolute",
    "report_name_pattern",
    "final_report_absolute",
}
RESULT_CONTRACT_FIELDS = {
    "schema_version",
    "stage_result_path",
    "reserved_fields",
    "self_check_argv",
}
RESULT_CONTRACT_RESERVED_FIELDS = ["gate_facts"]

# Exact semantic-handoff top-level manifest fields.
MANIFEST_TOP_LEVEL_FIELDS = {
    "schema_version",
    "build_id",
    "stage",
    "role",
    "iteration",
    "handoff_id",
    "artifact_access_policy",
    "allowed_artifacts",
    "registered_source_resources",
    "run_local_resources",
    "delegation_contract",
    "execution_context",
    "result_contract",
    "artifact_outputs",
}

DELEGATION_CONTRACT = {
    "mode": "framework_native_subagent",
    "fresh_context_required": True,
    "parent_must_not_execute_role": True,
}


def validate_query_cli_contract(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return ["execution_context.query_cli must be an object if present"]
    errors: list[str] = []
    if set(value) != QUERY_CLI_CONTRACT_FIELDS:
        errors.append(f"execution_context.query_cli must contain exactly {sorted(QUERY_CLI_CONTRACT_FIELDS)}")
    argv = value.get("prefix_argv")
    if not isinstance(argv, list) or len(argv) < 7:
        errors.append("execution_context.query_cli.prefix_argv is malformed")
    for key in ("request_directory_absolute", "result_directory_absolute"):
        if not isinstance(value.get(key), str) or not value[key]:
            errors.append(f"execution_context.query_cli.{key} must be a non-empty absolute path")
    if value.get("request_name_pattern") != QUERY_REQUEST_PATTERN:
        errors.append(f"execution_context.query_cli.request_name_pattern must be {QUERY_REQUEST_PATTERN!r}")
    if value.get("result_name_pattern") != QUERY_RESULT_PATTERN:
        errors.append(f"execution_context.query_cli.result_name_pattern must be {QUERY_RESULT_PATTERN!r}")
    return errors


def validate_validator_cli_contract(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return ["execution_context.validator_cli must be an object if present"]
    errors: list[str] = []
    if set(value) != VALIDATOR_CLI_CONTRACT_FIELDS:
        errors.append(f"execution_context.validator_cli must contain exactly {sorted(VALIDATOR_CLI_CONTRACT_FIELDS)}")
    argv = value.get("prefix_argv")
    if not isinstance(argv, list) or len(argv) < 7:
        errors.append("execution_context.validator_cli.prefix_argv is malformed")
    if not isinstance(value.get("report_directory_absolute"), str) or not value["report_directory_absolute"]:
        errors.append("execution_context.validator_cli.report_directory_absolute must be a non-empty absolute path")
    if value.get("report_name_pattern") != VALIDATOR_ATTEMPT_PATTERN:
        errors.append(f"execution_context.validator_cli.report_name_pattern must be {VALIDATOR_ATTEMPT_PATTERN!r}")
    if not isinstance(value.get("final_report_absolute"), str) or not value["final_report_absolute"]:
        errors.append("execution_context.validator_cli.final_report_absolute must be a non-empty absolute path")
    return errors


def validate_result_contract(contract: Any, *, stage: str, iteration: int) -> list[str]:
    errors: list[str] = []
    if not isinstance(contract, dict):
        return ["result_contract must be an object"]
    if set(contract) != RESULT_CONTRACT_FIELDS:
        errors.append(f"result_contract must contain exactly {sorted(RESULT_CONTRACT_FIELDS)}")
    if contract.get("schema_version") != "creator-stage-result-v1":
        errors.append("result_contract.schema_version must be creator-stage-result-v1")
    expected_path = stage_result_path(stage, iteration)
    if contract.get("stage_result_path") != expected_path:
        errors.append(f"result_contract.stage_result_path must be {expected_path!r}")
    if contract.get("reserved_fields") != RESULT_CONTRACT_RESERVED_FIELDS:
        errors.append(f"result_contract.reserved_fields must be {RESULT_CONTRACT_RESERVED_FIELDS!r}")
    argv = contract.get("self_check_argv")
    if not isinstance(argv, list) or len(argv) != 7 or argv[1] != "-B" or argv[3] != "--workspace" or argv[5] != "--result":
        errors.append("result_contract.self_check_argv is malformed")
    elif not all(isinstance(item, str) and item for item in argv):
        errors.append("result_contract.self_check_argv must contain only non-empty strings")
    elif Path(argv[2]).name != "validate_stage_output.py" or not Path(argv[2]).is_file():
        errors.append("result_contract.self_check_argv must reference validate_stage_output.py")
    elif not Path(argv[6]).is_absolute() or not argv[6].replace("\\", "/").endswith("/" + expected_path):
        errors.append(f"result_contract.self_check_argv must bind --result to the absolute {expected_path!r} path")
    return errors


def build_execution_context(
    *,
    workspace_absolute: str,
    handoff_directory_absolute: str,
    scratch_directory_absolute: str,
    delegation_id: str,
    query_cli: dict[str, Any] | None,
    validator_cli: dict[str, Any] | None,
) -> dict[str, Any]:
    context = {
        "workspace_absolute": workspace_absolute,
        "handoff_directory_absolute": handoff_directory_absolute,
        "scratch_directory_absolute": scratch_directory_absolute,
        "delegation_id": delegation_id,
        "query_cli": dict(query_cli) if query_cli is not None else None,
        "validator_cli": dict(validator_cli) if validator_cli is not None else None,
    }
    if query_cli is not None:
        errors = validate_query_cli_contract(query_cli)
        if errors:
            raise ValueError("; ".join(errors))
    if validator_cli is not None:
        errors = validate_validator_cli_contract(validator_cli)
        if errors:
            raise ValueError("; ".join(errors))
    return context


def build_role_execution_clis(
    *,
    python: str,
    creator_root: Path,
    stage: str,
    role: str,
    iteration: int,
    workspace_absolute: str,
    scratch_directory_absolute: str,
    delegation_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Structured ``query_cli`` / ``validator_cli`` per stage role (or ``null``).

    rule_inducer      -> query_cli present,  validator_cli null
    error_analyst     -> both null
    """
    if role == "rule_inducer":
        query_cli = build_multi_query_contract(
            python=python,
            query_protocol_absolute=str(creator_root / "scripts" / "query_protocol.py"),
            workspace_absolute=workspace_absolute,
            delegation_id_actual=delegation_id,
            scratch_directory_absolute=scratch_directory_absolute,
        )
        errors = validate_query_cli_contract(query_cli)
        if errors:
            raise ValueError("; ".join(errors))
        return query_cli, None
    return None, None


# ---------------------------------------------------------------------------
# Semantic-handoff top-level manifest exactness.
# ---------------------------------------------------------------------------

def _validate_query_prefix_argv(argv: Any, *, workspace_absolute: str, delegation_id: str) -> list[str]:
    """Round 4.3.3.3.2 §2: ``query_cli.prefix_argv`` must bind EXACTLY

        [absolute Python, "-B", absolute query_protocol.py,
         "--workspace", <execution_context.workspace_absolute>,
         "--delegation-id", <execution_context.delegation_id>]

    A syntactically valid contract that points at another workspace, delegation
    or interpreter is rejected the same way as a malformed one."""
    label = "execution_context.query_cli.prefix_argv"
    if not isinstance(argv, list) or len(argv) != 7:
        return [f"{label} must bind exactly 7 argv elements"]
    python_value, dash_b, script_value, workspace_flag, workspace_value, delegation_flag, delegation_value = argv
    errors: list[str] = []
    if not isinstance(python_value, str) or not os.path.isabs(python_value) or not os.path.isfile(python_value):
        errors.append(f"{label}[0] must be an absolute existing Python executable")
    if dash_b != "-B":
        errors.append(f"{label}[1] must be the literal -B flag")
    script_name = None
    if isinstance(script_value, str) and os.path.isabs(script_value):
        script_name = PurePosixPath(script_value.replace("\\", "/")).name
    if script_name != "query_protocol.py" or not (isinstance(script_value, str) and os.path.isfile(script_value)):
        errors.append(f"{label}[2] must be an absolute existing scripts/query_protocol.py path")
    if workspace_flag != "--workspace" or workspace_value != workspace_absolute:
        errors.append(f"{label} must bind --workspace to {workspace_absolute!r}")
    if delegation_flag != "--delegation-id" or delegation_value != delegation_id:
        errors.append(f"{label} must bind --delegation-id to {delegation_id!r}")
    return errors


def validate_handoff_manifest_exact(
    manifest: Any,
    *,
    stage: str,
    role: str,
    iteration: int,
    allowed_artifacts: Any = None,
    registered_source_resources: Any = None,
    run_local_resources: Any = None,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["input_manifest.json must be an object"]
    if set(manifest) != MANIFEST_TOP_LEVEL_FIELDS:
        errors.append(f"input_manifest.json must contain exactly {sorted(MANIFEST_TOP_LEVEL_FIELDS)}")
        return errors
    if manifest.get("schema_version") != SCHEMA_HANDOFF:
        errors.append(f"input_manifest.schema_version must be {SCHEMA_HANDOFF!r}")
    for field in ("build_id", "stage"):
        if not isinstance(manifest.get(field), str) or not manifest[field]:
            errors.append(f"input_manifest.{field} must be a non-empty string")
    if manifest.get("stage") != stage:
        errors.append(f"input_manifest.stage must be {stage!r}")
    role_value = manifest.get("role")
    if role_value != role:
        errors.append(f"input_manifest.role must be {role!r}")
    iteration_value = manifest.get("iteration")
    if iteration_value != iteration:
        errors.append(f"input_manifest.iteration must be {iteration!r}")
    if not isinstance(manifest.get("handoff_id"), str) or not manifest["handoff_id"].startswith("handoff-"):
        errors.append("input_manifest.handoff_id is malformed")
    policy = manifest.get("artifact_access_policy")
    if not isinstance(policy, dict) or set(policy) != {"input_artifact_types", "output_artifact_types"}:
        errors.append("input_manifest.artifact_access_policy must contain exactly input/output artifact type lists")
    if allowed_artifacts is not None and manifest.get("allowed_artifacts") != allowed_artifacts:
        errors.append("input_manifest.allowed_artifacts differs from the deterministic input set")
    if registered_source_resources is not None and manifest.get("registered_source_resources") != registered_source_resources:
        errors.append("input_manifest.registered_source_resources differs from the deterministic set")
    if run_local_resources is not None and manifest.get("run_local_resources") != run_local_resources:
        errors.append("input_manifest.run_local_resources differs from the deterministic set")
    if manifest.get("delegation_contract") != DELEGATION_CONTRACT:
        errors.append("input_manifest.delegation_contract must require a fresh framework-native subagent")
    context = manifest.get("execution_context")
    if not isinstance(context, dict) or set(context) != set(EXECUTION_CONTEXT_FIELDS):
        errors.append(f"input_manifest.execution_context must contain exactly {sorted(EXECUTION_CONTEXT_FIELDS)}")
    else:
        query_cli = context.get("query_cli")
        validator_cli = context.get("validator_cli")
        if query_cli is None and role == "rule_inducer":
            errors.append("input_manifest.execution_context.query_cli must be present for rule_inducer")
        if validator_cli is not None and role != "annotation_runner":
            # Round 4.3.3.3.2 §2: a VALID contract on the WRONG role is still
            # a contract-transport violation (cross-role injection).
            errors.append("input_manifest.execution_context.validator_cli must be null for this role")
        if validator_cli is None and role == "annotation_runner":
            errors.append("input_manifest.execution_context.validator_cli must be present for annotation_runner")
        if query_cli is not None and role != "rule_inducer":
            errors.append("input_manifest.execution_context.query_cli must be null for this role")
        if query_cli is not None:
            cli_errors = validate_query_cli_contract(query_cli)
            errors.extend(cli_errors)
            if not cli_errors:
                errors.extend(_validate_query_prefix_argv(
                    query_cli.get("prefix_argv"),
                    workspace_absolute=str(context.get("workspace_absolute")),
                    delegation_id=str(context.get("delegation_id")),
                ))
        if validator_cli is not None:
            errors.extend(validate_validator_cli_contract(validator_cli))
        if role == "error_analyst" and (query_cli is not None or validator_cli is not None):
            errors.append("input_manifest.execution_context CLIs must both be null for error_analyst")
    errors.extend(validate_result_contract(manifest.get("result_contract"), stage=stage, iteration=iteration))
    expected_artifact_outputs = {k: v for k, v in stage_output_paths(stage, iteration).items() if k in allowed_outputs(stage, role)}
    if manifest.get("artifact_outputs") != expected_artifact_outputs:
        errors.append("input_manifest.artifact_outputs differs from the fixed stage-output authority")
    return errors


# ---------------------------------------------------------------------------
# Multi-query access contract (Round 4.3.3.3 §3.3)
# ---------------------------------------------------------------------------

def build_multi_query_contract(
    *,
    python: str,
    query_protocol_absolute: str,
    workspace_absolute: str,
    delegation_id_actual: str,
    scratch_directory_absolute: str,
) -> dict[str, Any]:
    """Multi-query contract for Training-Query roles.

    Every placeholder shown in the plan is replaced by an actual value here.
    request/result directories live under the scratch and are created and
    verified by the Creator before the delegated child uses them.
    """
    return {
        "prefix_argv": [
            python,
            "-B",
            query_protocol_absolute,
            "--workspace",
            workspace_absolute,
            "--delegation-id",
            delegation_id_actual,
        ],
        "request_directory_absolute": f"{scratch_directory_absolute}/{QUERY_REQUESTS_DIR}",
        "result_directory_absolute": f"{scratch_directory_absolute}/{QUERY_RESULTS_DIR}",
        "request_name_pattern": QUERY_REQUEST_PATTERN,
        "result_name_pattern": QUERY_RESULT_PATTERN,
    }


# ---------------------------------------------------------------------------
# Validator repair contract (Round 4.3.3.3 §3.4)
# ---------------------------------------------------------------------------

def build_validator_repair_contract(
    *,
    python: str,
    validate_output_absolute: str,
    validation_input_absolute: str,
    predictions_absolute: str,
    iteration: int,
    workspace_absolute: str,
) -> dict[str, Any]:
    """Validator may run many times; repairs stay inside one child execution.

    attempt reports are contiguous and preserved; the final Validator Report
    equals the terminating attempt; Execution Receipt references every attempt.
    """
    return {
        "prefix_argv": [
            python,
            "-B",
            validate_output_absolute,
            "--input",
            validation_input_absolute,
            "--predictions",
            predictions_absolute,
        ],
        "report_directory_absolute": f"{workspace_absolute}/{VALIDATOR_ATTEMPTS_DIR.format(r=iteration)}",
        "report_name_pattern": VALIDATOR_ATTEMPT_PATTERN,
        "final_report_absolute": f"{workspace_absolute}/{VALIDATOR_FINAL_REPORT.format(r=iteration)}",
    }