from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
PLUGIN_PATH = ROOT / "data_process" / "ace2005" / "scripts" / "dataset_evaluator.py"
HARNESS_PATH = ROOT / "data-annotation-skill-creator" / "scripts" / "evaluator_harness.py"
VALIDATION_PATH = ROOT / "trial-data" / "ace2005-chinese-head-entity-mentions-unified-v1" / "validation.jsonl"


def unified(public_output: dict[str, object]) -> dict[str, object]:
    return {
        "sample_id": public_output["sample_id"],
        "input": {"sample_id": public_output["sample_id"], "text": public_output["text"]},
        "gold": {"entities": []},
        "public_output": public_output,
        "analysis_units": [],
        "source": {"partition": "validation"},
    }


def load_plugin():
    spec = importlib.util.spec_from_file_location("ace_dataset_evaluator", PLUGIN_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class AceDatasetEvaluatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.plugin = load_plugin()

    def test_self_test_v2(self) -> None:
        report = self.plugin.self_test()
        self.assertTrue(report["valid"], report)
        self.assertEqual(
            set(report["covered_cases"]),
            {"perfect", "partial", "empty_semantic_prediction", "task_specific"},
        )

    def test_exact_and_same_boundary_pairing_are_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            gold = root / "gold.jsonl"
            predictions = root / "predictions.jsonl"
            gold.write_text(
                json.dumps(unified({"sample_id": "s", "text": "甲乙", "annotation": "<PER>甲</PER><ORG>乙</ORG>"}), ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            predictions.write_text(
                json.dumps({"sample_id": "s", "text": "甲乙", "annotation": "<GPE>甲</GPE>乙"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            first = self.plugin.evaluate(gold, predictions)
            second = self.plugin.evaluate(gold, predictions)
        self.assertEqual(first, second)
        self.assertEqual([item["difference_id"] for item in first["differences"]], ["difference-000001", "difference-000002"])
        self.assertEqual(
            [item["category"] for item in first["differences"]],
            ["same_boundary_different_label", "gold_only"],
        )

    def test_validation_perfect_and_semantic_empty_oracles(self) -> None:
        rows = [json.loads(line) for line in VALIDATION_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(rows), 1086)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            perfect = root / "perfect.jsonl"
            empty = root / "empty.jsonl"
            perfect.write_text(
                "".join(json.dumps(row["public_output"], ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows),
                encoding="utf-8", newline="\n",
            )
            empty.write_text(
                "".join(json.dumps({"sample_id": row["sample_id"], "text": row["input"]["text"], "annotation": row["input"]["text"]}, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows),
                encoding="utf-8", newline="\n",
            )
            perfect_result = self.plugin.evaluate(VALIDATION_PATH, perfect)
            empty_result = self.plugin.evaluate(VALIDATION_PATH, empty)
            report = root / "report.json"
            completed = subprocess.run(
                [sys.executable, "-B", str(HARNESS_PATH), "--plugin", str(PLUGIN_PATH),
                 "--gold", str(VALIDATION_PATH), "--predictions", str(perfect),
                 "--skill-version", "v0", "--expected-records", str(len(rows)),
                 "--predicted-records", str(len(rows)), "--valid-records", str(len(rows)),
                 "--report", str(report)],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
        self.assertEqual(perfect_result["primary_metric"]["value"], 1.0)
        self.assertEqual(perfect_result["differences"], [])
        self.assertEqual(empty_result["primary_metric"]["value"], 0.0)
        self.assertGreater(len(empty_result["differences"]), 0)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, "")
        self.assertEqual(completed.stderr, "")

    def test_empty_file_is_infrastructure_failure_not_zero_score(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            empty = Path(temp) / "empty.jsonl"
            empty.write_text("", encoding="utf-8")
            result = self.plugin.evaluate(VALIDATION_PATH, empty)
        self.assertIsNone(result["primary_metric"]["value"])
        self.assertNotEqual(result["issues"], [])


if __name__ == "__main__":
    unittest.main()
