"""Mechanical smoke tests for the ACE annotation skill without corpus labels."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "data_process/ace2005/scripts"))

from build_ace_annotation_context import build_context

SKILL = ROOT / ".agents/skills/ace-head-mention-annotate"
VALIDATOR = SKILL / "scripts/validate_predictions.py"


def source(doc, index, text):
    return {
        "sample_id": f"{doc}::sent-{index:04d}", "doc_id": doc, "sentence_index": index,
        "split": "training", "text": text, "entities": [{"not_for_context": True}],
    }


def text_projection(row):
    return {key: row[key] for key in ("sample_id", "text")}


def dump(path, records):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")


class AceAnnotationSkillTests(unittest.TestCase):
    def test_context_is_same_document_and_input_order(self):
        a = source("a", 1, "前面的片段。")
        blank = source("a", 2, "  ")
        b = source("a", 3, "目标片段。")
        c = source("b", 1, "另一篇的片段。")
        got = list(build_context([text_projection(b), text_projection(a), text_projection(c)], [b, c, blank, a]))
        self.assertEqual(
            got,
            [
                {"sample_id": b["sample_id"], "previous_text": a["text"], "next_text": None},
                {"sample_id": a["sample_id"], "previous_text": None, "next_text": b["text"]},
                {"sample_id": c["sample_id"], "previous_text": None, "next_text": None},
            ],
        )

    def test_reject_out_of_scope_or_mutated_context_source(self):
        a = source("a", 1, "测试程序使用的合成文本。")
        target = text_projection(a)
        for source_rows, targets in (
            ([{**a, "split": "validation"}], [target]),
            ([a], [{**target, "text": target["text"] + "有改动"}]),
            ([a], [target, target]),
            ([a], [{**target, "entities": []}]),
        ):
            with self.subTest(source_rows=source_rows, targets=targets), self.assertRaises(ValueError):
                list(build_context(targets, source_rows))

    def run_validator(self, context_id="demo", append_context_text=False, add_gold=False):
        with tempfile.TemporaryDirectory(prefix="ace-skill-smoke-") as tmp:
            tmp = Path(tmp)
            inp, ctx, pred, report = (tmp / name for name in ("input", "context", "predictions", "report"))
            data = {"sample_id": "demo", "text": "工作人员已抵达。"}
            context = {"sample_id": context_id, "previous_text": "这不是标注目标。", "next_text": None}
            if add_gold:
                context["gold"] = []
            dump(inp, [data])
            dump(ctx, [context])
            ann = "<PER>工作人员</PER>已抵达。"
            if append_context_text:
                ann += context["previous_text"]
            dump(pred, [{**data, "annotation": ann}])
            run = subprocess.run(
                [sys.executable, "-B", str(VALIDATOR), "--input", str(inp), "--context", str(ctx),
                 "--predictions", str(pred), "--report", str(report)],
                cwd=tmp, capture_output=True, timeout=30, check=False,
            )
            return run.returncode, json.loads(report.read_bytes()) if report.exists() else None

    def test_valid_target_only_predictions_pass_from_other_cwd(self):
        code, report = self.run_validator()
        self.assertEqual(code, 0)
        self.assertTrue(report["valid"])
        self.assertEqual(report["counts"]["valid_records"], 1)

    def test_validator_rejects_context_copied_into_target(self):
        code, report = self.run_validator(append_context_text=True)
        self.assertEqual(code, 1)
        self.assertFalse(report["valid"])

    def test_validator_rejects_wrong_context_id_or_gold_field(self):
        for kwargs in ({"context_id": "another"}, {"add_gold": True}):
            with self.subTest(**kwargs):
                self.assertEqual(self.run_validator(**kwargs), (2, None))


if __name__ == "__main__":
    unittest.main()
