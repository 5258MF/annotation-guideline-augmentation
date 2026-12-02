"""Validate ACE skill inputs and outputs with the project's fixed Validator."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
CREATOR = ROOT / "data-annotation-skill-creator"
PLUGIN = ROOT / "data_process/ace2005/scripts/dataset_validator.py"
sys.path.insert(0, str(CREATOR))

from scripts.validator_harness import run_plugin_validation


def rows(path: Path):
    if not path.is_file() or path.is_symlink():
        raise ValueError("input or context is not a regular file")
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            if type(record) is not dict:
                raise ValueError("expected JSONL objects")
            yield record


def verify_context(input_path: Path, context_path: Path):
    if input_path.resolve() == context_path.resolve():
        raise ValueError("input and context paths must be distinct")
    seen = set()
    for target, context in zip(rows(input_path), rows(context_path), strict=True):
        sample_id = target.get("sample_id")
        if (set(target) != {"sample_id", "text"} or not isinstance(sample_id, str)
                or not sample_id or sample_id in seen or not isinstance(target["text"], str)
                or not target["text"].strip()):
            raise ValueError("invalid target or duplicate ID")
        if (set(context) != {"sample_id", "previous_text", "next_text"}
                or context["sample_id"] != sample_id
                or any(val is not None and (not isinstance(val, str) or not val.strip())
                       for val in (context["previous_text"], context["next_text"]))):
            raise ValueError("context fields, values or ordered sample IDs do not match")
        seen.add(sample_id)
    if not seen:
        raise ValueError("empty target/context batch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("input", "context", "predictions", "report"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    args = parser.parse_args()
    try:
        paths = (args.input, args.context, args.predictions, args.report)
        if len({path.resolve() for path in paths}) != len(paths) or args.report.is_symlink():
            raise ValueError("input, context, predictions and report must be distinct")
        if args.report.exists():
            raise ValueError("use a new validation report path")
        verify_context(args.input, args.context)
        report, code = run_plugin_validation(PLUGIN, args.input, args.predictions)
        with args.report.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (OSError, ValueError) as exc:
        # Avoid echoing potentially sensitive malformed input or model output.
        print(f"ACE validation input or report error ({type(exc).__name__}).", file=sys.stderr)
        return 2
    print(json.dumps({"valid": report["valid"], "counts": report["counts"]}, ensure_ascii=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
