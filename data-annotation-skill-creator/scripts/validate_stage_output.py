"""Read-only preflight for one semantic Stage Result and its submitted artifacts."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.annotation_common import load_json, make_report
from scripts.artifact_registry import load_registry
from scripts.build_state import validate_stage_result, validate_state
from scripts.stage_validators import validate_stage_submission


def validate_stage_output(workspace: Path, result_path: Path) -> dict[str, object]:
    """Run the same Stage Result + Stage Gate validators used by advance(), without mutation."""
    root = Path(workspace).resolve(strict=True)
    state = load_json(root / "build_state.json")
    state_report = validate_state(state)
    errors = [f"Build State: {item}" for item in state_report.get("errors", [])]
    try:
        result = load_json(Path(result_path).resolve(strict=True))
        Path(result_path).resolve().relative_to(root)
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        return make_report(errors + [f"Stage Result: {exc}"], [])
    result_report = validate_stage_result(result, state, root)
    errors.extend(f"Stage Result: {item}" for item in result_report.get("errors", []))
    if not errors:
        registry = load_registry(root)
        submission = validate_stage_submission(root, state, result, registry)
        errors.extend(submission.get("errors", []))
    return make_report(errors, [], [f"stage={state.get('current_stage')}"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = validate_stage_output(args.workspace, args.result)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        report = make_report([str(exc)], [])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report.get("valid"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
