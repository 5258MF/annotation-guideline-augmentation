"""Build ACE 2005 Chinese head-based entity mention sentence data.

The source authority is the 633 adjudicated Chinese APF/SGM document pairs.
All NAM, NOM, and PRO entity mentions are retained in the source layer.  A
flat recognition layer merges only identical ``(start, end, label)`` heads.
Model-facing Gold uses inline entity tags; numeric offsets remain internal
provenance and are never expected from a model.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import statistics
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


SOURCE_SCHEMA = "ace2005-chinese-head-entity-source-master-v1"
NORMALIZED_SCHEMA = "ace2005-chinese-head-entity-normalized-document-v1"
SENTENCE_SCHEMA = "ace2005-chinese-head-entity-sentence-v1"
SPLIT_SCHEMA = "ace2005-chinese-document-split-v1"
REPORT_SCHEMA = "ace2005-chinese-head-entity-build-report-v1"
ALLOWED_LABELS = ("PER", "ORG", "GPE", "LOC", "FAC", "VEH", "WEA")
ALLOWED_MENTION_TYPES = ("NAM", "NOM", "PRO")
GENRES = ("bn", "nw", "wl")
GENRE_ORDER = {genre: index for index, genre in enumerate(GENRES)}
STRUCTURAL_TAGS = frozenset({"TURN", "POST", "POSTER", "POSTDATE"})
EXPECTED_GENRES = {"bn": 298, "nw": 238, "wl": 97}
EXPECTED_DOCUMENTS = 633
EXPECTED_MENTION_TYPES = {"NAM": 14697, "NOM": 16278, "PRO": 3346}
EXPECTED_LABELS = {"PER": 14477, "GPE": 8743, "ORG": 6788, "FAC": 1699, "LOC": 1568, "VEH": 669, "WEA": 377}
EXPECTED_SOURCE_MENTIONS = 34321
EXPECTED_TARGETS = 34319
EXPECTED_HEAD_RELATIONS = {"same_range_duplicate": 2, "nested": 0, "partial_crossing": 0}
EXPECTED_EXTENT_RELATIONS = {"same_range_duplicate": 442, "nested": 11345, "partial_crossing": 0}
SPLIT_SIZES = {"training": 443, "validation": 95, "test": 95}
SPLIT_SEED = 42
EXPECTED_SPLIT_SOURCE_MENTIONS = {"training": 23831, "validation": 5354, "test": 5136}
EXPECTED_SPLIT_TARGETS = {"training": 23830, "validation": 5354, "test": 5135}
SOURCE_ZIP_SHA256 = "84AEF93C9DE75B9D6AD65BC0A77256C7C996BDFECD4E05A4C995915F46925470"
SOURCE_ZIP_RELATIVE = "source_datasets/ace_2005_Chinese.zip"
CORPUS_RELATIVE = "source_datasets/ace_2005_Chinese_raw/ace_2005_Chinese"
OUTPUT_RELATIVE = "datasets/ace2005_chinese_head_entity_mentions"

_TAG = re.compile(r"<\s*(/?)\s*([A-Za-z][A-Za-z0-9_-]*)([^>]*)>", re.S)
_REFERENCE = re.compile(r"&(?:amp|lt|gt|quot|apos|#[0-9]+|#x[0-9A-Fa-f]+);")
_REFERENCE_VALUES = {"&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&apos;": "'"}
_OPEN_ENTITY = re.compile(r"<([A-Z]+)>")
_CLOSE_ENTITY = re.compile(r"</([A-Z]+)>")
_TRAILING_CLOSERS = frozenset("”’」』》】）)]}\"")


class BuildError(RuntimeError):
    pass


@dataclass(frozen=True)
class Projection:
    text: str
    source_to_canonical: dict[int, int]
    source_length: int
    structure_boundaries: tuple[dict[str, Any], ...]
    reference_counts: dict[str, int]
    structure_tag_counts: dict[str, int]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def _write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    _write(path, ("\n".join(_json(record) for record in records) + "\n").encode("utf-8"))


def _decode_reference(token: str) -> str:
    if token in _REFERENCE_VALUES:
        return _REFERENCE_VALUES[token]
    if token.startswith("&#x"):
        value = int(token[3:-1], 16)
    elif token.startswith("&#"):
        value = int(token[2:-1], 10)
    else:
        raise BuildError(f"unsupported character reference: {token}")
    if value > 0x10FFFF or 0xD800 <= value <= 0xDFFF:
        raise BuildError(f"invalid Unicode code point: {token}")
    if not (value in (0x9, 0xA, 0xD) or value >= 0x20):
        raise BuildError(f"invalid XML character reference: {token}")
    return chr(value)


def project_sgm(raw: bytes) -> Projection:
    try:
        source = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise BuildError(f"SGM is not UTF-8: {exc}") from exc
    stack: list[str] = []
    canonical: list[str] = []
    mapping: dict[int, int] = {}
    boundaries: list[dict[str, Any]] = []
    reference_counts: Counter[str] = Counter()
    tag_counts: Counter[str] = Counter()
    source_position = 0
    text_open = 0
    text_close = 0
    cursor = 0

    def consume(chunk: str) -> None:
        nonlocal source_position
        in_text = "TEXT" in stack
        index = 0
        while index < len(chunk):
            if chunk[index] == "&":
                match = _REFERENCE.match(chunk, index)
                if match is None:
                    raise BuildError("malformed or unsupported character reference")
                token = match.group(0)
                decoded = _decode_reference(token)
                reference_counts[token] += 1
                if in_text:
                    target = len(canonical)
                    canonical.append(decoded)
                    for offset in range(source_position, source_position + len(token)):
                        mapping[offset] = target
                source_position += len(token)
                index = match.end()
            else:
                if in_text:
                    mapping[source_position] = len(canonical)
                    canonical.append(chunk[index])
                source_position += 1
                index += 1

    while cursor < len(source):
        opening = source.find("<", cursor)
        if opening < 0:
            consume(source[cursor:])
            cursor = len(source)
            break
        consume(source[cursor:opening])
        match = _TAG.match(source, opening)
        if match is None:
            raise BuildError(f"malformed SGML tag near byte-decoded index {opening}")
        closing = bool(match.group(1))
        name = match.group(2).upper()
        body = match.group(3).strip()
        self_closing = body.endswith("/")
        in_text_before = "TEXT" in stack
        if closing:
            if self_closing or not stack or stack[-1] != name:
                raise BuildError(f"unbalanced SGML closing tag: {name}")
            if name in STRUCTURAL_TAGS and in_text_before:
                boundaries.append({"canonical_offset": len(canonical), "tag": name, "edge": "close"})
                tag_counts[name] += 1
            stack.pop()
            if name == "TEXT":
                text_close += 1
        elif not self_closing:
            if name in STRUCTURAL_TAGS and in_text_before:
                boundaries.append({"canonical_offset": len(canonical), "tag": name, "edge": "open"})
                tag_counts[name] += 1
            stack.append(name)
            if name == "TEXT":
                text_open += 1
        cursor = match.end()
    if stack:
        raise BuildError(f"unclosed SGML tags: {stack}")
    if text_open != 1 or text_close != 1:
        raise BuildError(f"expected one TEXT element, got {text_open}/{text_close}")
    return Projection(
        "".join(canonical), mapping, source_position,
        tuple(boundaries), dict(reference_counts), dict(tag_counts),
    )


def map_source_span(projection: Projection, start: int, end_inclusive: int) -> tuple[int, int]:
    if start < 0 or end_inclusive < start or end_inclusive >= projection.source_length:
        raise BuildError(f"invalid APF span [{start},{end_inclusive}]")
    indexes = [projection.source_to_canonical.get(index) for index in range(start, end_inclusive + 1)]
    if any(index is None for index in indexes):
        raise BuildError(f"APF span outside TEXT [{start},{end_inclusive}]")
    unique = sorted(set(indexes))
    if unique != list(range(unique[0], unique[-1] + 1)):
        raise BuildError(f"discontinuous mapped span [{start},{end_inclusive}]")
    return unique[0], unique[-1] + 1


def _span_relations(items: list[dict[str, Any]], field: str) -> Counter[str]:
    result: Counter[str] = Counter()
    ordered = sorted(items, key=lambda item: (item[field]["start"], item[field]["end"], item["mention_id"]))
    for index, left in enumerate(ordered):
        ls, le = left[field]["start"], left[field]["end"]
        for right in ordered[index + 1:]:
            rs, re_ = right[field]["start"], right[field]["end"]
            if rs >= le and (ls, le) != (rs, re_):
                break
            if (ls, le) == (rs, re_):
                result["same_range_duplicate"] += 1
            elif (ls <= rs and re_ <= le) or (rs <= ls and le <= re_):
                result["nested"] += 1
            elif max(ls, rs) < min(le, re_):
                result["partial_crossing"] += 1
    return result


def _read_apf(path: Path) -> ET.Element:
    try:
        return ET.fromstring(path.read_bytes())
    except (OSError, ET.ParseError) as exc:
        raise BuildError(f"invalid APF XML: {path}: {exc}") from exc


def _source_ref(node: ET.Element, projection: Projection, name: str) -> dict[str, Any]:
    start_raw, end_raw = node.get("START"), node.get("END")
    if start_raw is None or end_raw is None:
        raise BuildError(f"{name} charseq missing coordinates")
    start_source, end_source = int(start_raw), int(end_raw)
    start, end = map_source_span(projection, start_source, end_source)
    text = "".join(node.itertext())
    if projection.text[start:end] != text:
        raise BuildError(f"{name} canonical text mismatch at [{start},{end})")
    return {
        "start": start,
        "end": end,
        "text": text,
        "source_start": start_source,
        "source_end_inclusive": end_source,
    }


def _build_document(apf: Path, sgm: Path, corpus_root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    projection = project_sgm(sgm.read_bytes())
    if "<" in projection.text or ">" in projection.text:
        raise BuildError(f"canonical plain text conflicts with inline syntax: {sgm}")
    root = _read_apf(apf)
    documents = root.findall("document")
    if len(documents) != 1:
        raise BuildError(f"expected one APF document: {apf}")
    document = documents[0]
    doc_id = document.get("DOCID")
    expected = apf.name[:-8]
    if not doc_id or doc_id != expected:
        raise BuildError(f"DOCID mismatch: {doc_id!r} != {expected!r}")
    genre = apf.parent.parent.name
    mentions: list[dict[str, Any]] = []
    labels: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    for entity in document.findall("entity"):
        label = entity.get("TYPE")
        entity_id = entity.get("ID")
        if label not in ALLOWED_LABELS or not entity_id:
            raise BuildError(f"invalid entity in {apf}: {entity_id!r}/{label!r}")
        for mention in entity.findall("entity_mention"):
            mention_type = mention.get("TYPE")
            mention_id = mention.get("ID")
            if mention_type not in ALLOWED_MENTION_TYPES or not mention_id:
                raise BuildError(f"invalid entity mention in {apf}: {mention_id!r}/{mention_type!r}")
            head_node = mention.find("./head/charseq")
            extent_node = mention.find("./extent/charseq")
            if head_node is None or extent_node is None:
                raise BuildError(f"mention missing head/extent: {mention_id}")
            head = _source_ref(head_node, projection, "head")
            extent = _source_ref(extent_node, projection, "extent")
            mentions.append({
                "mention_id": mention_id,
                "entity_id": entity_id,
                "mention_type": mention_type,
                "label": label,
                "head": head,
                "extent": extent,
            })
            labels[label] += 1
            kinds[mention_type] += 1
    mentions.sort(key=lambda item: (item["head"]["start"], item["head"]["end"], item["label"], item["mention_id"]))
    groups: dict[tuple[int, int, str], list[dict[str, Any]]] = defaultdict(list)
    for mention in mentions:
        groups[(mention["head"]["start"], mention["head"]["end"], mention["label"])].append(mention)
    targets: list[dict[str, Any]] = []
    for target_index, ((start, end, label), sources) in enumerate(sorted(groups.items()), start=1):
        targets.append({
            "target_id": f"{doc_id}::target-{target_index:04d}",
            "label": label,
            "start": start,
            "end": end,
            "text": projection.text[start:end],
            "source_mentions": sources,
        })
    target_relations = _span_relations(
        [{"mention_id": item["target_id"], "span": {"start": item["start"], "end": item["end"]}} for item in targets],
        "span",
    )
    if target_relations:
        raise BuildError(f"recognition targets are not flat in {doc_id}: {dict(target_relations)}")
    record = {
        "schema_version": SOURCE_SCHEMA,
        "sample_id": f"ace2005-zh-{genre}-{doc_id}",
        "doc_id": doc_id,
        "genre": genre,
        "text": projection.text,
        "source_mentions": mentions,
        "recognition_targets": targets,
        "structure_boundaries": list(projection.structure_boundaries),
        "source": {
            "sgm": sgm.relative_to(corpus_root).as_posix(),
            "apf": apf.relative_to(corpus_root).as_posix(),
        },
    }
    stats = {
        "labels": labels,
        "mention_types": kinds,
        "head_relations": _span_relations(mentions, "head"),
        "extent_relations": _span_relations(mentions, "extent"),
        "references": Counter(projection.reference_counts),
        "structure_tags": Counter(projection.structure_tag_counts),
    }
    return record, stats


def build_split_manifest(records: list[dict[str, Any]]) -> dict[str, Any]:
    documents = sorted(records, key=lambda item: (GENRE_ORDER[item["genre"]], item["doc_id"]))
    random.Random(SPLIT_SEED).shuffle(documents)
    split_ids = {
        "training": [item["doc_id"] for item in documents[:443]],
        "validation": [item["doc_id"] for item in documents[443:538]],
        "test": [item["doc_id"] for item in documents[538:]],
    }
    return {
        "schema_version": SPLIT_SCHEMA,
        "seed": SPLIT_SEED,
        "algorithm": "sort_by_genre_order_and_doc_id_then_random.Random(seed).shuffle_then_slice_443_95_95",
        "genre_order": list(GENRES),
        **split_ids,
    }


def _line_run_boundaries(text: str) -> list[dict[str, Any]]:
    boundaries: list[dict[str, Any]] = []
    index = 0
    while index < len(text):
        if text[index] not in "\r\n":
            index += 1
            continue
        start = index
        logical = 0
        while index < len(text) and text[index] in "\r\n":
            if text[index] == "\r" and index + 1 < len(text) and text[index + 1] == "\n":
                index += 2
            else:
                index += 1
            logical += 1
        if logical >= 2:
            boundaries.append({"canonical_offset": index, "tag": "LINE_BREAK_RUN", "edge": "after", "logical_breaks": logical})
    return boundaries


def normalize_plain(text: str, boundary_events: list[dict[str, Any]]) -> tuple[str, list[int], list[dict[str, Any]]]:
    by_position: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for event in boundary_events:
        position = event.get("canonical_offset")
        if not isinstance(position, int) or isinstance(position, bool) or position < 0 or position > len(text):
            raise BuildError(f"invalid hard boundary event: {event!r}")
        by_position[position].append(event)
    output: list[str] = []
    projected: list[dict[str, Any]] = []
    for position in range(len(text) + 1):
        for event in sorted(by_position.get(position, []), key=lambda item: (item["tag"], item["edge"])):
            projected.append({"position": len(output), "source": event["tag"], "edge": event["edge"]})
        if position < len(text) and text[position] not in "\r\n":
            output.append(text[position])
    compact: list[dict[str, Any]] = []
    seen: set[tuple[int, str, str]] = set()
    for event in projected:
        key = (event["position"], event["source"], event["edge"])
        if key not in seen:
            compact.append(event)
            seen.add(key)
    positions = sorted({item["position"] for item in compact})
    return "".join(output), positions, compact


def insert_inline_tags(text: str, targets: list[dict[str, Any]]) -> str:
    tagged = text
    for target in sorted(targets, key=lambda item: (item["start"], item["end"], item["label"]), reverse=True):
        start, end, label = target["start"], target["end"], target["label"]
        if text[start:end] != target["text"]:
            raise BuildError(f"target slice mismatch before inline insertion: {target['target_id']}")
        tagged = tagged[:end] + f"</{label}>" + tagged[end:]
        tagged = tagged[:start] + f"<{label}>" + tagged[start:]
    return tagged


def parse_inline(annotation: str) -> tuple[str, list[dict[str, Any]]]:
    plain: list[str] = []
    entities: list[dict[str, Any]] = []
    active: tuple[str, int] | None = None
    index = 0
    while index < len(annotation):
        if annotation[index] != "<":
            if annotation[index] == ">":
                raise BuildError("literal > in inline annotation")
            plain.append(annotation[index])
            index += 1
            continue
        opening = _OPEN_ENTITY.match(annotation, index)
        closing = _CLOSE_ENTITY.match(annotation, index)
        if opening:
            label = opening.group(1)
            if label not in ALLOWED_LABELS or active is not None:
                raise BuildError(f"invalid or nested opening tag at {index}")
            active = (label, len(plain))
            index = opening.end()
        elif closing:
            label = closing.group(1)
            if label not in ALLOWED_LABELS or active is None or active[0] != label:
                raise BuildError(f"invalid closing tag at {index}")
            if len(plain) == active[1]:
                raise BuildError("empty inline entity")
            entities.append({"label": label, "start": active[1], "end": len(plain), "text": "".join(plain[active[1]:])})
            active = None
            index = closing.end()
        else:
            raise BuildError(f"malformed inline tag at {index}")
    if active is not None:
        raise BuildError("unclosed inline entity")
    return "".join(plain), entities


def _sentence_boundaries(text: str, hard_positions: list[int]) -> list[int]:
    boundaries = {0, len(text), *hard_positions}
    index = 0
    while index < len(text):
        end: int | None = None
        if text[index] in "。！？!?":
            end = index + 1
            while end < len(text) and text[end] in "。！？!?":
                end += 1
        elif text[index] == "…":
            cursor = index
            while cursor < len(text) and text[cursor] == "…":
                cursor += 1
            if cursor - index >= 2:
                end = cursor
        elif text[index] == ".":
            cursor = index
            while cursor < len(text) and text[cursor] == ".":
                cursor += 1
            if cursor - index >= 3:
                end = cursor
        if end is None:
            index += 1
            continue
        while end < len(text) and text[end] in _TRAILING_CLOSERS:
            end += 1
        boundaries.add(end)
        index = end
    return sorted(boundaries)


def _sentence_records(document: dict[str, Any]) -> list[dict[str, Any]]:
    text = document["text"]
    targets = document["recognition_targets"]
    boundaries = _sentence_boundaries(text, document["hard_boundary_positions"])
    for target in targets:
        for boundary in boundaries[1:-1]:
            if target["start"] < boundary < target["end"]:
                raise BuildError(f"sentence boundary splits target {target['target_id']} at {boundary}")
    sentences: list[dict[str, Any]] = []
    sentence_number = 0
    for start, end in zip(boundaries, boundaries[1:]):
        if end <= start:
            continue
        sentence_number += 1
        sentence_text = text[start:end]
        local_targets: list[dict[str, Any]] = []
        for target in targets:
            if start <= target["start"] and target["end"] <= end:
                local_targets.append({
                    "target_id": target["target_id"],
                    "label": target["label"],
                    "start": target["start"] - start,
                    "end": target["end"] - start,
                    "text": target["text"],
                    "source_mentions": target["source_mentions"],
                })
        annotation = insert_inline_tags(sentence_text, local_targets)
        parsed_text, parsed = parse_inline(annotation)
        expected = [{key: item[key] for key in ("label", "start", "end", "text")} for item in local_targets]
        if parsed_text != sentence_text or parsed != expected:
            raise BuildError(f"sentence inline round-trip failed: {document['doc_id']}::{sentence_number}")
        sentences.append({
            "schema_version": SENTENCE_SCHEMA,
            "sample_id": f"{document['doc_id']}::sent-{sentence_number:04d}",
            "doc_id": document["doc_id"],
            "genre": document["genre"],
            "split": document["split"],
            "sentence_index": sentence_number,
            "document_start": start,
            "document_end": end,
            "text": sentence_text,
            "annotation": annotation,
            "entities": local_targets,
        })
    assigned = sum(len(item["entities"]) for item in sentences)
    if assigned != len(targets):
        raise BuildError(f"sentence target conservation failed for {document['doc_id']}: {assigned} != {len(targets)}")
    return sentences


def _percentile(values: list[int], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    if lower == upper:
        return float(ordered[lower])
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _readme() -> str:
    return """# ACE 2005 Chinese Head-based Entity Mention Recognition

This dataset is a deterministic experiment projection of the 633 adjudicated
Chinese ACE 2005 documents.  It recognizes all NAM, NOM, and PRO entity
mentions using ACE head boundaries and seven entity labels.  Mention form is
retained only as provenance.  Model-facing Gold is the complete sentence with
flat inline entity tags; models do not predict numeric offsets.

The source master retains 34,321 source identities.  Two pairs of identities
map to identical span-level targets, yielding 34,319 recognition targets.
Documents are shuffled once with Python `random.Random(42)` after stable
genre/doc-id sorting, sliced 443/95/95, and frozen in `split_manifest.json`.
The split files contain every sentence span with nonzero character length,
including entity-free and whitespace-only spans.  Their later use as negative
examples is deliberately left to experiment design.

All CR/LF characters are removed from experiment text.  Runs of two or more
line breaks and TURN/POST/POSTER/POSTDATE SGML edges survive as zero-width hard
boundary metadata used by sentence segmentation.  Other whitespace is kept.

Coordinate systems are deliberately separate.  `source_master.jsonl` head
`start/end` values address its source-faithful canonical TEXT projection;
`source_start/source_end_inclusive` preserve APF coordinates.  Normalized
document target offsets address `normalized_documents.jsonl`, while sentence
entity offsets are sentence-local verification references.  The future model
interface uses only `sample_id`, `text`, and full inline `annotation` text.

Files:

- `source_master.jsonl`: all source identities and merged recognition targets;
- `split_manifest.json`: frozen document assignment and order;
- `normalized_documents.jsonl`: newline-free document projection plus hard
  boundary metadata;
- `training.jsonl`, `validation.jsonl`, `test.jsonl`: sentence projections.

This directory is derived from licensed source material and is not a
replacement for the ACE distribution.
"""


def build_dataset(corpus_root: Path, source_zip: Path, output_dir: Path, report_path: Path, *, enforce_profile: bool = True) -> dict[str, Any]:
    corpus_root = corpus_root.resolve()
    source_zip = source_zip.resolve()
    output_dir = output_dir.resolve()
    apfs: list[Path] = []
    for genre in GENRES:
        directory = corpus_root / "data" / "Chinese" / genre / "adj"
        if not directory.is_dir():
            raise BuildError(f"missing ADJ directory: {directory}")
        apfs.extend(sorted(directory.glob("*.apf.xml")))
    records: list[dict[str, Any]] = []
    genres: Counter[str] = Counter()
    labels: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    head_relations: Counter[str] = Counter()
    extent_relations: Counter[str] = Counter()
    references: Counter[str] = Counter()
    structure_tags: Counter[str] = Counter()
    for apf in apfs:
        sgm = apf.with_name(apf.name[:-8] + ".sgm")
        if not sgm.is_file() or sgm.is_symlink():
            raise BuildError(f"missing paired SGM: {sgm}")
        record, stats = _build_document(apf, sgm, corpus_root)
        records.append(record)
        genres[record["genre"]] += 1
        labels.update(stats["labels"])
        kinds.update(stats["mention_types"])
        head_relations.update(stats["head_relations"])
        extent_relations.update(stats["extent_relations"])
        references.update(stats["references"])
        structure_tags.update(stats["structure_tags"])
    records.sort(key=lambda item: (GENRE_ORDER[item["genre"]], item["doc_id"]))
    zip_hash = _sha256(source_zip)
    if enforce_profile:
        checks = [
            (len(records), EXPECTED_DOCUMENTS, "document count"),
            (dict(genres), EXPECTED_GENRES, "genre counts"),
            (dict(kinds), EXPECTED_MENTION_TYPES, "mention type counts"),
            (dict(labels), EXPECTED_LABELS, "label counts"),
            (sum(kinds.values()), EXPECTED_SOURCE_MENTIONS, "source mention count"),
            (sum(len(item["recognition_targets"]) for item in records), EXPECTED_TARGETS, "target count"),
            ({key: head_relations[key] for key in EXPECTED_HEAD_RELATIONS}, EXPECTED_HEAD_RELATIONS, "head relations"),
            ({key: extent_relations[key] for key in EXPECTED_EXTENT_RELATIONS}, EXPECTED_EXTENT_RELATIONS, "extent relations"),
            (zip_hash, SOURCE_ZIP_SHA256, "source ZIP SHA-256"),
        ]
        for actual, expected, name in checks:
            if actual != expected:
                raise BuildError(f"{name} mismatch: {actual!r} != {expected!r}")

    manifest = build_split_manifest(records)
    split_for_doc = {doc_id: split for split in SPLIT_SIZES for doc_id in manifest[split]}
    source_by_split: Counter[str] = Counter()
    targets_by_split: Counter[str] = Counter()
    genres_by_split: dict[str, Counter[str]] = {split: Counter() for split in SPLIT_SIZES}
    labels_by_split: dict[str, Counter[str]] = {split: Counter() for split in SPLIT_SIZES}
    types_by_split: dict[str, Counter[str]] = {split: Counter() for split in SPLIT_SIZES}
    normalized_records: list[dict[str, Any]] = []
    sentence_by_split: dict[str, list[dict[str, Any]]] = {split: [] for split in SPLIT_SIZES}
    line_stats: Counter[str] = Counter()
    record_by_doc_id = {record["doc_id"]: record for record in records}
    processing_records = [
        record_by_doc_id[doc_id]
        for split in SPLIT_SIZES
        for doc_id in manifest[split]
    ]
    if len(processing_records) != len(records) or len(record_by_doc_id) != len(records):
        raise BuildError("split manifest does not identify each source document exactly once")
    for record in processing_records:
        split = split_for_doc.get(record["doc_id"])
        if split is None:
            raise BuildError(f"document absent from split manifest: {record['doc_id']}")
        source_by_split[split] += len(record["source_mentions"])
        targets_by_split[split] += len(record["recognition_targets"])
        genres_by_split[split][record["genre"]] += 1
        labels_by_split[split].update(mention["label"] for mention in record["source_mentions"])
        types_by_split[split].update(mention["mention_type"] for mention in record["source_mentions"])
        events = list(record["structure_boundaries"]) + _line_run_boundaries(record["text"])
        tagged = insert_inline_tags(record["text"], record["recognition_targets"])
        normalized_tagged = tagged.replace("\r", "").replace("\n", "")
        normalized_text, parsed = parse_inline(normalized_tagged)
        plain_normalized, hard_positions, hard_events = normalize_plain(record["text"], events)
        if normalized_text != plain_normalized:
            raise BuildError(f"tagged/plain normalization mismatch: {record['doc_id']}")
        if len(parsed) != len(record["recognition_targets"]):
            raise BuildError(f"normalized target count mismatch: {record['doc_id']}")
        expected_parsed: list[dict[str, Any]] = []
        for target, actual in zip(record["recognition_targets"], parsed):
            expected_surface = target["text"].replace("\r", "").replace("\n", "")
            if actual["label"] != target["label"] or actual["text"] != expected_surface:
                raise BuildError(f"normalized target identity mismatch: {target['target_id']}")
            expected_parsed.append({
                "target_id": target["target_id"],
                "label": actual["label"],
                "start": actual["start"],
                "end": actual["end"],
                "text": actual["text"],
                "source_mentions": target["source_mentions"],
            })
        line_stats["carriage_returns"] += record["text"].count("\r")
        line_stats["line_feeds"] += record["text"].count("\n")
        line_stats["hard_boundary_events"] += len(hard_events)
        normalized = {
            "schema_version": NORMALIZED_SCHEMA,
            "sample_id": record["sample_id"],
            "doc_id": record["doc_id"],
            "genre": record["genre"],
            "split": split,
            "text": normalized_text,
            "hard_boundary_positions": hard_positions,
            "hard_boundary_events": hard_events,
            "recognition_targets": expected_parsed,
        }
        normalized_records.append(normalized)
        sentence_by_split[split].extend(_sentence_records(normalized))

    if enforce_profile:
        if dict(source_by_split) != EXPECTED_SPLIT_SOURCE_MENTIONS:
            raise BuildError(f"split source counts mismatch: {dict(source_by_split)}")
        if dict(targets_by_split) != EXPECTED_SPLIT_TARGETS:
            raise BuildError(f"split target counts mismatch: {dict(targets_by_split)}")
        for split in SPLIT_SIZES:
            if any(labels_by_split[split][label] == 0 for label in ALLOWED_LABELS):
                raise BuildError(f"split {split} does not contain every entity label")
            if any(types_by_split[split][kind] == 0 for kind in ALLOWED_MENTION_TYPES):
                raise BuildError(f"split {split} does not contain every mention type")

    _write_jsonl(output_dir / "source_master.jsonl", records)
    _write(output_dir / "split_manifest.json", (_json(manifest) + "\n").encode("utf-8"))
    _write_jsonl(output_dir / "normalized_documents.jsonl", normalized_records)
    for split, sentences in sentence_by_split.items():
        _write_jsonl(output_dir / f"{split}.jsonl", sentences)
    _write(output_dir / "README.md", _readme().encode("utf-8"))

    all_sentences = [item for split in SPLIT_SIZES for item in sentence_by_split[split]]
    lengths = [len(item["text"]) for item in all_sentences]
    entity_counts = [len(item["entities"]) for item in all_sentences]
    duplicate_groups = [
        {
            "doc_id": record["doc_id"],
            "target_id": target["target_id"],
            "label": target["label"],
            "text": target["text"],
            "source_mention_ids": [mention["mention_id"] for mention in target["source_mentions"]],
            "source_entity_ids": [mention["entity_id"] for mention in target["source_mentions"]],
            "mention_types": [mention["mention_type"] for mention in target["source_mentions"]],
        }
        for record in records
        for target in record["recognition_targets"]
        if len(target["source_mentions"]) > 1
    ]
    files = ["README.md", "source_master.jsonl", "split_manifest.json", "normalized_documents.jsonl", "training.jsonl", "validation.jsonl", "test.jsonl"]
    report = {
        "schema_version": REPORT_SCHEMA,
        "status": "generated",
        "source": {"corpus": CORPUS_RELATIVE, "zip": SOURCE_ZIP_RELATIVE, "zip_sha256": zip_hash},
        "task": {"mention_types": list(ALLOWED_MENTION_TYPES), "boundary": "head", "labels": list(ALLOWED_LABELS)},
        "counts": {
            "documents": len(records), "genres": dict(genres), "source_mentions": sum(kinds.values()),
            "mention_types": dict(kinds), "source_labels": dict(labels),
            "recognition_targets": sum(len(item["recognition_targets"]) for item in records),
            "head_relations": {key: head_relations[key] for key in EXPECTED_HEAD_RELATIONS},
            "extent_relations": {key: extent_relations[key] for key in EXPECTED_EXTENT_RELATIONS},
        },
        "duplicate_groups": duplicate_groups,
        "split": {
            "seed": SPLIT_SEED,
            "documents": dict(SPLIT_SIZES),
            "genres": {split: {genre: genres_by_split[split][genre] for genre in GENRES} for split in SPLIT_SIZES},
            "source_mentions": dict(source_by_split),
            "recognition_targets": dict(targets_by_split),
            "mention_types": {split: {kind: types_by_split[split][kind] for kind in ALLOWED_MENTION_TYPES} for split in SPLIT_SIZES},
            "source_labels": {split: {label: labels_by_split[split][label] for label in ALLOWED_LABELS} for split in SPLIT_SIZES},
        },
        "normalization": {**dict(line_stats), "structure_tag_edges": dict(structure_tags), "character_references": dict(references)},
        "sentences": {
            "total": len(all_sentences),
            "by_split": {split: len(items) for split, items in sentence_by_split.items()},
            "with_entities": sum(bool(item["entities"]) for item in all_sentences),
            "without_entities": sum(not item["entities"] for item in all_sentences),
            "whitespace_only": sum(not item["text"].strip() for item in all_sentences),
            "length": {"min": min(lengths), "median": statistics.median(lengths), "p90": _percentile(lengths, .9), "p95": _percentile(lengths, .95), "max": max(lengths)},
            "entities_per_sentence": {"min": min(entity_counts), "median": statistics.median(entity_counts), "p90": _percentile(entity_counts, .9), "p95": _percentile(entity_counts, .95), "max": max(entity_counts)},
        },
        "conservation": {"source_identities": sum(len(target["source_mentions"]) for record in normalized_records for target in record["recognition_targets"]), "recognition_targets": sum(len(item["entities"]) for item in all_sentences), "zero_target_drop": True, "zero_target_invention": True},
        "outputs": {name: {"path": f"{OUTPUT_RELATIVE}/{name}", "sha256": _sha256(output_dir / name), "bytes": (output_dir / name).stat().st_size} for name in files},
        "experiment_boundary": {"creator_run_performed": False, "creator_core_modified_by_this_task": False, "adapter_or_validator_created": False},
    }
    _write(report_path, (_json(report) + "\n").encode("utf-8"))
    return report


def default_paths() -> tuple[Path, Path, Path, Path]:
    root = Path(__file__).resolve().parents[3]
    return (
        root / CORPUS_RELATIVE,
        root / SOURCE_ZIP_RELATIVE,
        root / "datasets" / "ace2005_chinese_head_entity_mentions",
        root / "data_process" / "ace2005" / "reports" / "head_entity_build_report.json",
    )


def main(argv: Iterable[str] | None = None) -> int:
    corpus, source_zip, output, report = default_paths()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-root", type=Path, default=corpus)
    parser.add_argument("--source-zip", type=Path, default=source_zip)
    parser.add_argument("--output-dir", type=Path, default=output)
    parser.add_argument("--report", type=Path, default=report)
    parser.add_argument("--no-enforce-profile", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        result = build_dataset(args.corpus_root, args.source_zip, args.output_dir, args.report, enforce_profile=not args.no_enforce_profile)
    except (BuildError, OSError, ValueError) as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        return 2
    print(_json({"status": result["status"], "documents": result["counts"]["documents"], "source_mentions": result["counts"]["source_mentions"], "targets": result["counts"]["recognition_targets"], "sentences": result["sentences"]["total"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
