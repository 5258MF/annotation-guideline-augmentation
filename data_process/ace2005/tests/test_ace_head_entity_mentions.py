from __future__ import annotations

import importlib.util
import random
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
BUILDER_PATH = ROOT / "data_process" / "ace2005" / "scripts" / "build_ace_head_entity_mentions.py"
SPEC = importlib.util.spec_from_file_location("ace_head_entity_builder", BUILDER_PATH)
assert SPEC and SPEC.loader
builder = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = builder
SPEC.loader.exec_module(builder)


class SgmProjectionTests(unittest.TestCase):
    def test_raw_projection_keeps_content_and_structure_side_channel(self) -> None:
        raw = (
            "<DOC><DOCID>outside</DOCID><TEXT>甲\n<TURN>中&amp;文</TURN>"
            "\n\n<POST><POSTER>李辛</POSTER>说</POST></TEXT></DOC>"
        ).encode("utf-8")
        projected = builder.project_sgm(raw)
        self.assertEqual(projected.text, "甲\n中&文\n\n李辛说")
        self.assertEqual(projected.reference_counts, {"&amp;": 1})
        self.assertEqual(projected.structure_tag_counts, {"TURN": 2, "POST": 2, "POSTER": 2})
        self.assertNotIn("outside", projected.text)

    def test_numeric_references_are_decoded_without_html_entities(self) -> None:
        projected = builder.project_sgm(b"<DOC><TEXT>&#20013;&#x6587;&lt;&gt;&quot;&apos;</TEXT></DOC>")
        self.assertEqual(projected.text, "中文<>\"'")
        with self.assertRaises(builder.BuildError):
            builder.project_sgm(b"<DOC><TEXT>&nbsp;</TEXT></DOC>")
        with self.assertRaises(builder.BuildError):
            builder.project_sgm(b"<DOC><TEXT>&#xD800;</TEXT></DOC>")

    def test_text_element_must_be_unique_and_markup_balanced(self) -> None:
        with self.assertRaises(builder.BuildError):
            builder.project_sgm(b"<DOC><TEXT>a</TEXT><TEXT>b</TEXT></DOC>")
        with self.assertRaises(builder.BuildError):
            builder.project_sgm(b"<DOC><TEXT>a</DOC>")


class SourceAndTargetTests(unittest.TestCase):
    @staticmethod
    def _write_pair(root: Path, text: str, entities: str, doc_id: str = "D") -> tuple[Path, Path]:
        directory = root / "data" / "Chinese" / "bn" / "adj"
        directory.mkdir(parents=True)
        sgm = directory / f"{doc_id}.sgm"
        apf = directory / f"{doc_id}.apf.xml"
        sgm.write_text(f"<DOC><TEXT>{text}</TEXT></DOC>", encoding="utf-8", newline="")
        apf.write_text(
            f"<source_file><document DOCID=\"{doc_id}\">{entities}</document></source_file>",
            encoding="utf-8", newline="",
        )
        return apf, sgm

    @staticmethod
    def _entity(entity_id: str, mention_id: str, mention_type: str, label: str, start: int, end: int, text: str) -> str:
        return (
            f'<entity ID="{entity_id}" TYPE="{label}"><entity_mention ID="{mention_id}" TYPE="{mention_type}">'
            f'<extent><charseq START="{start}" END="{end}">{text}</charseq></extent>'
            f'<head><charseq START="{start}" END="{end}">{text}</charseq></head>'
            '</entity_mention></entity>'
        )

    def test_same_target_merges_source_identities_without_loss(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            entities = self._entity("E1", "M1", "PRO", "PER", 0, 2, "他 们")
            entities += self._entity("E2", "M2", "PRO", "PER", 0, 2, "他 们")
            apf, sgm = self._write_pair(root, "他 们", entities)
            record, stats = builder._build_document(apf, sgm, root)
            self.assertEqual(len(record["source_mentions"]), 2)
            self.assertEqual(len(record["recognition_targets"]), 1)
            self.assertEqual(
                [item["mention_id"] for item in record["recognition_targets"][0]["source_mentions"]],
                ["M1", "M2"],
            )
            self.assertEqual(stats["head_relations"]["same_range_duplicate"], 1)

    def test_overlapping_recognition_targets_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            entities = self._entity("E1", "M1", "NAM", "PER", 0, 1, "甲乙")
            entities += self._entity("E2", "M2", "NOM", "ORG", 1, 2, "乙丙")
            apf, sgm = self._write_pair(root, "甲乙丙", entities)
            with self.assertRaisesRegex(builder.BuildError, "not flat"):
                builder._build_document(apf, sgm, root)

    def test_unknown_entity_type_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            entities = self._entity("E1", "M1", "NAM", "UNKNOWN", 0, 0, "甲")
            apf, sgm = self._write_pair(root, "甲", entities)
            with self.assertRaisesRegex(builder.BuildError, "invalid entity"):
                builder._build_document(apf, sgm, root)


class InlineAndNormalizationTests(unittest.TestCase):
    def test_right_to_left_insertion_supports_adjacent_entities(self) -> None:
        targets = [
            {"target_id": "t1", "label": "PER", "start": 0, "end": 1, "text": "甲"},
            {"target_id": "t2", "label": "ORG", "start": 1, "end": 2, "text": "乙"},
        ]
        annotation = builder.insert_inline_tags("甲乙", targets)
        self.assertEqual(annotation, "<PER>甲</PER><ORG>乙</ORG>")
        text, entities = builder.parse_inline(annotation)
        self.assertEqual(text, "甲乙")
        self.assertEqual(entities, [
            {"label": "PER", "start": 0, "end": 1, "text": "甲"},
            {"label": "ORG", "start": 1, "end": 2, "text": "乙"},
        ])

    def test_entity_internal_soft_lf_is_removed_and_offsets_rebuilt(self) -> None:
        target = {"target_id": "t", "label": "PER", "start": 3, "end": 7, "text": "马英\n久"}
        tagged = builder.insert_inline_tags("ABC马英\n久XYZ", [target])
        normalized = tagged.replace("\n", "")
        text, entities = builder.parse_inline(normalized)
        self.assertEqual(text, "ABC马英久XYZ")
        self.assertEqual(entities, [{"label": "PER", "start": 3, "end": 6, "text": "马英久"}])

    def test_hard_boundary_side_channel_survives_newline_deletion(self) -> None:
        text = "甲\n\n乙\n丙"
        events = builder._line_run_boundaries(text)
        normalized, positions, projected = builder.normalize_plain(text, events)
        self.assertEqual(normalized, "甲乙丙")
        self.assertEqual(positions, [1])
        self.assertEqual(projected, [{"position": 1, "source": "LINE_BREAK_RUN", "edge": "after"}])

    def test_malformed_inline_forms_fail_closed(self) -> None:
        invalid = [
            "<PER></PER>",
            "<PER>甲<ORG>乙</ORG></PER>",
            "<PER>甲</ORG>",
            "<BAD>甲</BAD>",
            "甲<PER>乙",
            "甲>乙",
        ]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(builder.BuildError):
                builder.parse_inline(value)

    def test_text_tampering_is_detected_before_insertion(self) -> None:
        target = {"target_id": "t", "label": "PER", "start": 0, "end": 1, "text": "乙"}
        with self.assertRaisesRegex(builder.BuildError, "slice mismatch"):
            builder.insert_inline_tags("甲", [target])


class SentenceAndSplitTests(unittest.TestCase):
    def test_sentence_boundary_inside_entity_fails_closed(self) -> None:
        document = {
            "doc_id": "D", "genre": "bn", "split": "training",
            "text": "甲。乙", "hard_boundary_positions": [],
            "recognition_targets": [{
                "target_id": "T", "label": "PER", "start": 0, "end": 3,
                "text": "甲。乙", "source_mentions": [],
            }],
        }
        with self.assertRaisesRegex(builder.BuildError, "splits target"):
            builder._sentence_records(document)

    def test_trailing_quote_belongs_to_preceding_sentence(self) -> None:
        self.assertEqual(builder._sentence_boundaries("他说：“好！”然后走。", []), [0, 7, 11])

    def test_split_manifest_is_simple_seeded_shuffle_and_disjoint_cover(self) -> None:
        records = []
        for index in range(633):
            genre = "bn" if index < 298 else "nw" if index < 536 else "wl"
            records.append({"doc_id": f"D{index:04d}", "genre": genre})
        actual = builder.build_split_manifest(records)
        ordered = sorted(records, key=lambda item: (builder.GENRE_ORDER[item["genre"]], item["doc_id"]))
        random.Random(42).shuffle(ordered)
        self.assertEqual(actual["training"], [item["doc_id"] for item in ordered[:443]])
        self.assertEqual(actual["validation"], [item["doc_id"] for item in ordered[443:538]])
        self.assertEqual(actual["test"], [item["doc_id"] for item in ordered[538:]])
        all_ids = actual["training"] + actual["validation"] + actual["test"]
        self.assertEqual((len(all_ids), len(set(all_ids))), (633, 633))


if __name__ == "__main__":
    unittest.main()
