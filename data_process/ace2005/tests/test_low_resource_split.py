from __future__ import annotations

import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
BUILDER = ROOT / "data_process/ace2005/scripts/build_low_resource_split.py"
RICH = ROOT / "datasets/ace2005_chinese_head_entity_mentions"
BASE = ROOT / "trial-data/ace2005-chinese-head-entity-mentions-unified-v1"
FROZEN = ROOT / "trial-data/ace2005-chinese-head-entity-mentions-low-resource-v1"
FILES = {"seed/training.jsonl", "development/validation.jsonl", "annotation-input/input.jsonl",
         "scoring-only/reference.jsonl", "scoring-only/split-manifest.json"}


def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]


class AceLowResourceSplitTests(unittest.TestCase):
    def test_rebuild_byte_identical_with_test_files_absent(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for target, source, names in (
                (root / "base", BASE, ("training.jsonl", "validation.jsonl")),
                (root / "rich", RICH, ("training.jsonl", "validation.jsonl", "split_manifest.json")),
            ):
                target.mkdir()
                for name in names:
                    shutil.copyfile(source / name, target / name)
            output = root / "low"
            completed = subprocess.run([sys.executable, "-B", str(BUILDER), "--base-dir", str(root / "base"),
                                        "--rich-dir", str(root / "rich"), "--output", str(output)],
                                       capture_output=True)
            self.assertEqual(completed.returncode, 0, completed.stderr.decode("utf-8", errors="replace"))
            self.assertEqual({file.relative_to(output).as_posix() for file in output.rglob("*") if file.is_file()}, FILES)
            for name in FILES:
                self.assertEqual((output / name).read_bytes(), (FROZEN / name).read_bytes(), name)

    def test_scope_coverage_and_gold_free_export(self) -> None:
        report = json.loads((FROZEN / "scoring-only/split-manifest.json").read_bytes())
        self.assertEqual((report["base_split_seed"], report["selection_seed"]), (42, 42))
        self.assertFalse(report["test_rows_read"])
        seed = rows(FROZEN / "seed/training.jsonl")
        dev = rows(FROZEN / "development/validation.jsonl")
        gold = rows(FROZEN / "scoring-only/reference.jsonl")
        inputs = rows(FROZEN / "annotation-input/input.jsonl")
        self.assertEqual(tuple(map(len, (seed, dev, gold))), (500, 100, 1500))
        self.assertEqual(inputs, [row["input"] for row in gold])
        self.assertTrue(all(set(row) == {"sample_id", "text"} for row in inputs))
        training, validation = rows(BASE / "training.jsonl"), rows(BASE / "validation.jsonl")
        random.Random(42).shuffle(training)
        random.Random(42).shuffle(validation)
        self.assertEqual((seed, dev, gold), (training[:500], validation[:100], training[500:2000]))
        self.assertEqual(len({row["sample_id"] for row in seed + dev + gold}), 2100)
        document_sets = [{row["source"]["doc_id"] for row in group} for group in (seed, dev, gold)]
        self.assertFalse((document_sets[0] | document_sets[2]) & document_sets[1])
        self.assertEqual(len(document_sets[0] & document_sets[2]), report["shared_seed_expansion_documents"])
        for group in ("seed", "development", "expansion_offline_coverage"):
            self.assertEqual(set(report[group]["label_counts"]), {"FAC", "GPE", "LOC", "ORG", "PER", "VEH", "WEA"})
            self.assertEqual(set(report[group]["mention_form_counts"]), {"NAM", "NOM", "PRO"})
        for label in ("VEH", "WEA"):
            self.assertGreaterEqual(report["seed"]["label_counts"][label], 15)
            self.assertGreaterEqual(report["seed"]["label_document_counts"][label], 5)
            self.assertGreaterEqual(report["development"]["label_document_counts"][label], 2)
