"""Build the ACE augmentation experiment split without reading Test rows."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory

from build_ace_head_entity_mentions import SPLIT_SEED as BASE_SEED
from build_ace_unified_prepared import EXPECTED_RECORDS, TOP_LEVEL_FIELDS, read_jsonl, write_jsonl


ROOT = Path(__file__).resolve().parents[3]
BASE = ROOT / "trial-data/ace2005-chinese-head-entity-mentions-unified-v1"
RICH = ROOT / "datasets/ace2005_chinese_head_entity_mentions"
OUTPUT = ROOT / "trial-data/ace2005-chinese-head-entity-mentions-low-resource-v1"
LABELS = frozenset(("FAC", "GPE", "LOC", "ORG", "PER", "VEH", "WEA"))
FORMS = frozenset(("NAM", "NOM", "PRO"))
GENRES = frozenset(("bn", "nw", "wl"))
RARE = ("VEH", "WEA")
SEED = 42


def load_split(name: str, expected_docs: set[str], expected_rows: int, base_dir: Path,
               rich_dir: Path) -> tuple[list[dict], dict[str, dict]]:
    if name not in {"training", "validation"}:
        raise ValueError("low-resource selection may only read Training or Validation")
    rows = read_jsonl(base_dir / f"{name}.jsonl")
    rich = read_jsonl(rich_dir / f"{name}.jsonl")
    provenance = {row["sample_id"]: row for row in rich if row["text"].strip()}
    if (len(rows) != expected_rows or len(provenance) != expected_rows
            or sum(bool(row["text"].strip()) for row in rich) != expected_rows
            or {row["sample_id"] for row in rows} != provenance.keys()):
        raise ValueError(f"source row coverage mismatch: {name}")
    documents: dict[str, str] = {}
    for row in rows:
        parsed = provenance[row["sample_id"]]
        source = row["source"]
        doc_id, genre = source["doc_id"], source["genre"]
        entities = parsed["entities"]
        expected = [{key: unit[key] for key in ("label", "text", "start", "end")} for unit in entities]
        if (tuple(row) != TOP_LEVEL_FIELDS or set(row["input"]) != {"sample_id", "text"}
                or row["input"] != {"sample_id": row["sample_id"], "text": parsed["text"]}
                or source["partition"] != name or parsed["split"] != name
                or parsed["doc_id"] != doc_id or genre not in GENRES or parsed["genre"] != genre
                or source["sentence_index"] != parsed["sentence_index"]
                or row["analysis_units"] != expected or row["gold"] != {"entities": expected}
                or row["public_output"] != {**row["input"], "annotation": parsed["annotation"]}):
            raise ValueError(f"source projection mismatch: {name}: {row['sample_id']}")
        if documents.setdefault(doc_id, genre) != genre:
            raise ValueError(f"document genre mismatch: {doc_id}")
        for unit in entities:
            mentions = unit["source_mentions"]
            if not mentions or unit["label"] not in LABELS:
                raise ValueError("invalid source entity")
            for mention in mentions:
                if mention["mention_type"] not in FORMS or mention["label"] != unit["label"]:
                    raise ValueError("invalid mention provenance")
    if documents.keys() != expected_docs:
        raise ValueError(f"source document coverage mismatch: {name}")
    return rows, provenance


def summarise(rows: list[dict], provenance: dict[str, dict]) -> dict:
    labels, forms = Counter(), Counter()
    label_docs = defaultdict(set)
    doc_genres = {}
    negatives = 0
    for row in rows:
        parsed = provenance[row["sample_id"]]
        doc_id = parsed["doc_id"]
        doc_genres[doc_id] = parsed["genre"]
        negatives += not parsed["entities"]
        for unit in parsed["entities"]:
            label = unit["label"]
            labels[label] += 1
            label_docs[label].add(doc_id)
            forms.update(mention["mention_type"] for mention in unit["source_mentions"])
    return {"records": len(rows), "documents": len(doc_genres), "document_ids": sorted(doc_genres),
            "ordered_sample_ids": [row["sample_id"] for row in rows],
            "label_counts": dict(sorted(labels.items())),
            "label_document_counts": {label: len(ids) for label, ids in sorted(label_docs.items())},
            "mention_form_counts": dict(sorted(forms.items())),
            "genres_by_document": dict(sorted(Counter(doc_genres.values()).items())),
            "no_entity_records": negatives}


def covered(stats: dict) -> bool:
    return (stats["label_counts"].keys() == LABELS and stats["mention_form_counts"].keys() == FORMS
            and stats["genres_by_document"].keys() == GENRES and stats["no_entity_records"] > 0)


def check_coverage(name: str, stats: dict) -> None:
    issues = []
    if not covered(stats):
        issues.append(f"labels={stats['label_counts']}, forms={stats['mention_form_counts']}, "
                      f"genres={stats['genres_by_document']}, no_entity={stats['no_entity_records']}")
    for label in RARE:
        count = stats["label_counts"].get(label, 0)
        documents = stats["label_document_counts"].get(label, 0)
        if (name == "seed" and (count < 15 or documents < 5)) or (name == "development" and documents < 2):
            issues.append(f"{label}: {count} mentions / {documents} documents")
    if issues:
        raise ValueError(f"{name} failed post-selection coverage (no resampling): {'; '.join(issues)}")


def build(output: Path, base_dir: Path = BASE, rich_dir: Path = RICH) -> dict:
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    manifest_bytes = (rich_dir / "split_manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    split = {name: set(manifest[name]) for name in ("training", "validation", "test")}
    if (manifest.get("seed") != BASE_SEED or [len(split[name]) for name in split] != [443, 95, 95]
            or len(set.union(*split.values())) != 633
            or any(len(split[name]) != len(manifest[name]) for name in split)):
        raise ValueError("unexpected ACE source document split metadata")
    train, train_provenance = load_split("training", split["training"], EXPECTED_RECORDS["training"], base_dir, rich_dir)
    dev, dev_provenance = load_split("validation", split["validation"], EXPECTED_RECORDS["validation"], base_dir, rich_dir)
    # Shuffle in canonical JSONL line order, with independent fresh RNG instances.
    random.Random(SEED).shuffle(train)
    random.Random(SEED).shuffle(dev)
    seed_rows, dev_rows, expansion_rows = train[:500], dev[:100], train[500:2000]
    if tuple(map(len, (seed_rows, dev_rows, expansion_rows))) != (500, 100, 1500):
        raise ValueError("insufficient rows for exact selection sizes")
    if len({row["sample_id"] for row in seed_rows + dev_rows + expansion_rows}) != len(seed_rows + dev_rows + expansion_rows):
        raise ValueError("sample ID overlap")
    seed_stats = summarise(seed_rows, train_provenance)
    dev_stats = summarise(dev_rows, dev_provenance)
    expansion_stats = summarise(expansion_rows, train_provenance)
    for name, stats in (("seed", seed_stats), ("development", dev_stats), ("expansion", expansion_stats)):
        check_coverage(name, stats)
    report = {"schema_version": "ace2005-low-resource-sentence-split-v1", "base_split_seed": BASE_SEED,
              "base_document_manifest_sha256": sha256(manifest_bytes).hexdigest(), "selection_seed": SEED,
              "input_order": "canonical JSONL file order", "shuffle": "random.Random(42).shuffle, fresh RNG per partition",
              "training_slices": {"seed": [0, 500], "expansion": [500, 2000]}, "validation_slice": [0, 100],
              "seed": seed_stats, "development": dev_stats,
              "expansion_offline_coverage": expansion_stats,
              "shared_seed_expansion_documents": len(set(seed_stats["document_ids"]) & set(expansion_stats["document_ids"])),
              "unused_training_records": len(train) - len(seed_rows) - len(expansion_rows),
              "unused_validation_records": len(dev) - len(dev_rows), "test_rows_read": False}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".ace-low-resource-", dir=output.parent) as temp:
        stage = Path(temp) / "dataset"
        write_jsonl(stage / "seed/training.jsonl", seed_rows)
        write_jsonl(stage / "development/validation.jsonl", dev_rows)
        write_jsonl(stage / "annotation-input/input.jsonl", [row["input"] for row in expansion_rows])
        write_jsonl(stage / "scoring-only/reference.jsonl", expansion_rows)
        (stage / "scoring-only/split-manifest.json").write_bytes(
            (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        stage.rename(output)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--base-dir", type=Path, default=BASE)
    parser.add_argument("--rich-dir", type=Path, default=RICH)
    args = parser.parse_args()
    report = build(args.output.absolute(), args.base_dir.absolute(), args.rich_dir.absolute())
    print(json.dumps({key: {k: v for k, v in report[key].items() if k not in {"document_ids", "ordered_sample_ids"}}
                      for key in ("seed", "development", "expansion_offline_coverage")}))
