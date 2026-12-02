"""Operator-only: project one preceding and one following ACE training fragment."""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TRAINING_TEXT_SOURCE = ROOT / "datasets/ace2005_chinese_head_entity_mentions/training.jsonl"


def rows(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError("expected a regular JSONL file")
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            data = json.loads(line)
            if type(data) is not dict:
                raise ValueError("expected JSON objects")
            yield data


def build_context(targets, source):
    docs = defaultdict(dict)
    source_ids = set()
    for row in source:
        if row.get("split") != "training":
            raise ValueError("context source must be training only")
        doc_id, index, sample_id, text = (row[key] for key in ("doc_id", "sentence_index", "sample_id", "text"))
        if (not isinstance(doc_id, str) or not doc_id or type(index) is not int or index < 1
                or not isinstance(text, str) or sample_id != f"{doc_id}::sent-{index:04d}"
                or sample_id in source_ids or index in docs[doc_id]):
            raise ValueError("invalid or duplicate training fragment identity")
        source_ids.add(sample_id)
        docs[doc_id][index] = (sample_id, text)

    windows = {}
    for doc in docs.values():
        ordered = [(sample_id, text) for _, (sample_id, text) in sorted(doc.items()) if text.strip()]
        for index, (sample_id, text) in enumerate(ordered):
            previous_text = ordered[index - 1][1] if index > 0 else None
            next_text = ordered[index + 1][1] if index + 1 < len(ordered) else None
            windows[sample_id] = (text, previous_text, next_text)

    seen = set()
    for row in targets:
        if set(row) != {"sample_id", "text"} or not isinstance(row["sample_id"], str):
            raise ValueError("target rows must be gold-free sample_id/text only")
        sample_id = row["sample_id"]
        if sample_id in seen or sample_id not in windows or row["text"] != windows[sample_id][0]:
            raise ValueError("duplicate target or mismatch with the canonical training text")
        seen.add(sample_id)
        _, previous_text, next_text = windows[sample_id]
        yield {"sample_id": sample_id, "previous_text": previous_text, "next_text": next_text}
    if not seen:
        raise ValueError("empty target batch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.output.is_symlink() or args.output.exists():
            raise ValueError("output must not already exist")
        output = list(build_context(rows(args.input), rows(TRAINING_TEXT_SOURCE)))
        with args.output.open("x", encoding="utf-8", newline="\n") as handle:
            for row in output:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except (OSError, ValueError, KeyError) as exc:
        print(f"ACE context preparation failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"records": len(output), "context_window": [1, 1],
                      "at_least_one_neighbor": sum(r["previous_text"] is not None or r["next_text"] is not None
                                                   for r in output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
