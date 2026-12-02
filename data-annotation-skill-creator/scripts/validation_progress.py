"""Classify deterministic Validator progress without hashing error reports."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

try:
    from .annotation_common import load_json
except ImportError:
    from annotation_common import load_json


def normalized_issues(report: Any) -> tuple[tuple[Any, ...], ...]:
    if not isinstance(report, dict) or not isinstance(report.get("issues"), list):
        raise ValueError("Validator report must contain issues[]")
    normalized: list[tuple[Any, ...]] = []
    for index, issue in enumerate(report["issues"]):
        if not isinstance(issue, dict):
            raise ValueError(f"issues[{index}] must be an object")
        normalized.append((
            issue.get("record_index"),
            str(issue.get("path", "")),
            str(issue.get("code", "")),
            str(issue.get("severity", "")),
            str(issue.get("message", "")),
        ))
    return tuple(sorted(normalized, key=lambda item: tuple("" if value is None else str(value) for value in item)))


def repair_decision(history: list[Any], current: Any) -> dict[str, Any]:
    if not isinstance(current, dict):
        raise ValueError("current Validator report must be an object")
    issues = normalized_issues(current)
    if current.get("fatal") is True or any(item[3] == "fatal" for item in issues):
        return {"decision": "fatal", "continue_repair": False, "issue_count": len(issues)}
    if current.get("valid") is True and not issues:
        return {"decision": "complete", "continue_repair": False, "issue_count": 0}
    previous = [normalized_issues(item) for item in history]
    if issues in previous:
        return {
            "decision": "no_progress",
            "continue_repair": False,
            "issue_count": len(issues),
            "reason": "the same normalized issue list appeared again",
        }
    return {"decision": "repair", "continue_repair": True, "issue_count": len(issues)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Decide whether deterministic output repair should continue")
    parser.add_argument("current", type=Path)
    parser.add_argument("--previous", action="append", type=Path, default=[])
    args = parser.parse_args()
    try:
        result = repair_decision([load_json(path) for path in args.previous], load_json(args.current))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        parser.exit(2, f"cannot evaluate Validator progress: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["decision"] == "complete" else 1 if result["decision"] in {"repair", "no_progress"} else 2)


if __name__ == "__main__":
    main()
