from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
BUILDER_PATH = ROOT / "data_process" / "ace2005" / "scripts" / "build_ace_unified_prepared.py"
VERIFIER_PATH = ROOT / "data_process" / "ace2005" / "scripts" / "verify_ace_unified_prepared.py"
RICH = ROOT / "datasets" / "ace2005_chinese_head_entity_mentions"
UNIFIED = ROOT / "trial-data" / "ace2005-chinese-head-entity-mentions-unified-v1"


def module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(value)
    return value


class AceUnifiedPreparedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.builder = module(BUILDER_PATH, "ace_unified_builder")
        cls.verifier = module(VERIFIER_PATH, "ace_unified_verifier")

    def test_formal_dataset_and_independent_verifier(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            report = self.verifier.verify(RICH, UNIFIED, Path(name) / "report.json", BUILDER_PATH)
        self.assertEqual(report["status"], "ACCEPTED")
        self.assertEqual(report["records"], {"training": 4841, "validation": 1086, "test": 1070})
        self.assertEqual(sum(report["recognition_targets"].values()), 34319)

    def test_projection_has_exact_roles_and_preserves_negative(self) -> None:
        rich = self.builder.read_jsonl(RICH / "training.jsonl")
        positive = next(row for row in rich if row["text"].strip() and row["entities"])
        negative = next(row for row in rich if row["text"].strip() and not row["entities"])
        projected = self.builder.project_record(positive, "training")
        self.assertEqual(list(projected), list(self.builder.TOP_LEVEL_FIELDS))
        self.assertEqual(projected["gold"]["entities"], projected["analysis_units"])
        self.assertEqual(projected["public_output"]["sample_id"], projected["sample_id"])
        negative_projected = self.builder.project_record(negative, "training")
        self.assertEqual(negative_projected["analysis_units"], [])
        self.assertEqual(negative_projected["public_output"]["annotation"], negative["text"])

    def test_regeneration_is_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            self.builder.build(RICH, root / "out", root / "report.json")
            for filename in ("README.md", "training.jsonl", "validation.jsonl", "test.jsonl"):
                self.assertEqual((root / "out" / filename).read_bytes(), (UNIFIED / filename).read_bytes())


if __name__ == "__main__":
    unittest.main()
