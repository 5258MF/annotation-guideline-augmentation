"""Read-only preflight for one authorized Audit packet's semantic output."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.annotation_common import load_json, make_report
from scripts.artifact_registry import load_registry
from scripts.audit_reducer import _load_packet, validate_sample_decisions, validate_semantic_verdict, verify_packet_collection


def _registered_path(root: Path, state: dict, registry: dict, kind: str) -> Path:
    artifact_id = state.get("artifacts", {}).get(kind)
    entry = next((item for item in registry.get("artifacts", []) if item.get("artifact_id") == artifact_id), None)
    if not isinstance(entry, dict):
        raise ValueError(f"registered {kind} is required")
    return root / entry["path"]


def validate_audit_output(workspace: Path, packet: Path) -> dict[str, object]:
    root = Path(workspace).resolve(strict=True)
    packet_root = Path(packet).resolve(strict=True)
    packet_root.relative_to(root)
    state = load_json(root / "build_state.json")
    registry = load_registry(root)
    errors = verify_packet_collection(packet_root)
    if errors:
        return make_report(errors, [])
    try:
        contract = load_json(_registered_path(root, state, registry, "dataset_task_contract"))
        training = [json.loads(line) for line in _registered_path(root, state, registry, "normalized_training").read_text(encoding="utf-8").splitlines() if line]
        receipt, verdict, rows = _load_packet(packet_root)
        errors.extend(validate_semantic_verdict(verdict, receipt, contract))
        errors.extend(validate_sample_decisions(rows, training)["errors"])
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        errors.append(str(exc))
    return make_report(errors, [], [f"packet={packet_root.relative_to(root).as_posix()}"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--packet", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = validate_audit_output(args.workspace, args.packet)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        report = make_report([str(exc)], [])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report.get("valid"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
