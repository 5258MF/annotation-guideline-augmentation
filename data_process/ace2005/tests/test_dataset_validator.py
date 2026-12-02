from __future__ import annotations

import json
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CREATOR_ROOT = ROOT / "data-annotation-skill-creator"
PLUGIN = ROOT / "data_process" / "ace2005" / "scripts" / "dataset_validator.py"
HARNESS = CREATOR_ROOT / "scripts" / "validator_harness.py"
VALIDATION = ROOT / "trial-data" / "ace2005-chinese-head-entity-mentions-unified-v1" / "validation.jsonl"

if str(CREATOR_ROOT) not in sys.path:
    sys.path.insert(0, str(CREATOR_ROOT))

from scripts.validator_contract import run_dataset_validator_self_test, validate_dataset_validator_source


class AceDatasetValidatorTests(unittest.TestCase):
    def _jsonl(self, path: Path, rows: list[object]) -> None:
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")

    def test_source_and_self_test_contract(self):
        self.assertEqual(validate_dataset_validator_source(PLUGIN), [])
        result = run_dataset_validator_self_test(PLUGIN)
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["exit_code"], 0)

    def test_malformed_slot_is_not_compacted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._jsonl(root / "input.jsonl", [{"sample_id": "a", "text": "甲"}, {"sample_id": "b", "text": "乙"}, {"sample_id": "c", "text": "丙"}])
            (root / "predictions.jsonl").write_text('{"sample_id":"a","text":"甲","annotation":"甲"}\n{bad\n{"sample_id":"c","text":"丙","annotation":"丙"}\n', encoding="utf-8")
            spec = importlib.util.spec_from_file_location("ace_validator_test", PLUGIN)
            module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
            report = module.validate(root / "input.jsonl", root / "predictions.jsonl")
        self.assertEqual(report["counts"], {"expected_records": 3, "parsed_records": 2, "valid_records": 2})
        self.assertEqual(report["issues"][0]["record_index"], 1)

    def test_mechanically_legal_predictions_are_not_semantically_judged(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._jsonl(root / "input.jsonl", [{"sample_id": "a", "text": "中国，代表团"}])
            self._jsonl(root / "predictions.jsonl", [{"sample_id": "a", "text": "中国，代表团", "annotation": "<PER>中国</PER>，<ORG>代表团</ORG>"}])
            spec = importlib.util.spec_from_file_location("ace_validator_test2", PLUGIN)
            module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
            report = module.validate(root / "input.jsonl", root / "predictions.jsonl")
        self.assertEqual(report["issues"], [])

    def test_real_validation_passes_fixed_harness(self):
        rows = [json.loads(line) for line in VALIDATION.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(rows), 1086)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._jsonl(root / "input.jsonl", [row["input"] for row in rows])
            self._jsonl(root / "predictions.jsonl", [row["public_output"] for row in rows])
            (root / "dataset_validator.py").write_bytes(PLUGIN.read_bytes())
            (root / "validate_output.py").write_bytes(HARNESS.read_bytes())
            completed = subprocess.run([sys.executable, "-B", "validate_output.py", "--input", "input.jsonl", "--predictions", "predictions.jsonl", "--report", "report.json"], cwd=root, capture_output=True, text=True, encoding="utf-8", check=False)
            report = json.loads((root / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual((completed.stdout, completed.stderr), ("", ""))
        self.assertEqual(report["counts"], {"expected_records": len(rows), "parsed_records": len(rows), "valid_records": len(rows)})
        self.assertEqual(report["issues"], [])


if __name__ == "__main__":
    unittest.main()
