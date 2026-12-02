"""Independently verify the ACE Chinese head entity-mention projection.

This verifier intentionally does not import the builder.  It reads the raw
SGM/APF pairs again, reconstructs the source and experiment layers with its
own scanner and projection code, checks every serialized record, and finally
runs the builder in a temporary directory to establish byte-identical
regeneration.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable


SOURCE_SCHEMA = "ace2005-chinese-head-entity-source-master-v1"
NORMALIZED_SCHEMA = "ace2005-chinese-head-entity-normalized-document-v1"
SENTENCE_SCHEMA = "ace2005-chinese-head-entity-sentence-v1"
SPLIT_SCHEMA = "ace2005-chinese-document-split-v1"
REPORT_SCHEMA = "ace2005-chinese-head-entity-verification-report-v1"
LABELS = ("PER", "ORG", "GPE", "LOC", "FAC", "VEH", "WEA")
MENTION_TYPES = ("NAM", "NOM", "PRO")
GENRES = ("bn", "nw", "wl")
GENRE_RANK = {name: rank for rank, name in enumerate(GENRES)}
STRUCTURE_NAMES = frozenset({"TURN", "POST", "POSTER", "POSTDATE"})
EXPECTED_ZIP_HASH = "84AEF93C9DE75B9D6AD65BC0A77256C7C996BDFECD4E05A4C995915F46925470"
EXPECTED_GENRES = {"bn": 298, "nw": 238, "wl": 97}
EXPECTED_TYPES = {"NAM": 14697, "NOM": 16278, "PRO": 3346}
EXPECTED_LABELS = {"PER": 14477, "GPE": 8743, "ORG": 6788, "FAC": 1699, "LOC": 1568, "VEH": 669, "WEA": 377}
EXPECTED_SOURCE = 34321
EXPECTED_TARGETS = 34319
EXPECTED_HEAD = {"same_range_duplicate": 2, "nested": 0, "partial_crossing": 0}
EXPECTED_EXTENT = {"same_range_duplicate": 442, "nested": 11345, "partial_crossing": 0}
EXPECTED_SPLIT_DOCS = {"training": 443, "validation": 95, "test": 95}
EXPECTED_SPLIT_SOURCE = {"training": 23831, "validation": 5354, "test": 5136}
EXPECTED_SPLIT_TARGETS = {"training": 23830, "validation": 5354, "test": 5135}
ENTITY_TAGS = frozenset(LABELS)
TRAILING = frozenset("”’」』》】）)]}\"")

TAG_PATTERN = re.compile(r"<\s*(/?)\s*([A-Za-z][A-Za-z0-9_-]*)([^>]*)>", re.S)
REF_PATTERN = re.compile(r"&(?:amp|lt|gt|quot|apos|#[0-9]+|#x[0-9A-Fa-f]+);")
REF_VALUES = {"&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&apos;": "'"}
INLINE_TOKEN = re.compile(r"</?([A-Z]+)>")


class VerificationError(RuntimeError):
    pass


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def decode_reference(token: str) -> str:
    if token in REF_VALUES:
        return REF_VALUES[token]
    if token.startswith("&#x"):
        point = int(token[3:-1], 16)
    elif token.startswith("&#"):
        point = int(token[2:-1], 10)
    else:
        raise VerificationError(f"unsupported character reference {token!r}")
    if point > 0x10FFFF or 0xD800 <= point <= 0xDFFF:
        raise VerificationError(f"invalid Unicode scalar {token!r}")
    if not (point in (9, 10, 13) or point >= 32):
        raise VerificationError(f"invalid XML character reference {token!r}")
    return chr(point)


def scan_sgm(raw: bytes) -> dict[str, Any]:
    try:
        source = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise VerificationError(f"invalid SGM UTF-8: {exc}") from exc
    tag_stack: list[str] = []
    projected_chars: list[str] = []
    coordinate_map: dict[int, int] = {}
    structure_events: list[dict[str, Any]] = []
    references: Counter[str] = Counter()
    structure_counts: Counter[str] = Counter()
    source_coordinate = 0
    text_starts = text_ends = 0
    position = 0

    def accept_text(segment: str) -> None:
        nonlocal source_coordinate
        keep = "TEXT" in tag_stack
        local = 0
        while local < len(segment):
            if segment[local] == "&":
                match = REF_PATTERN.match(segment, local)
                if match is None:
                    raise VerificationError("unsupported or malformed SGM character reference")
                token = match.group(0)
                character = decode_reference(token)
                references[token] += 1
                if keep:
                    destination = len(projected_chars)
                    projected_chars.append(character)
                    for raw_position in range(source_coordinate, source_coordinate + len(token)):
                        coordinate_map[raw_position] = destination
                source_coordinate += len(token)
                local = match.end()
            else:
                if keep:
                    coordinate_map[source_coordinate] = len(projected_chars)
                    projected_chars.append(segment[local])
                source_coordinate += 1
                local += 1

    while position < len(source):
        marker = source.find("<", position)
        if marker < 0:
            accept_text(source[position:])
            position = len(source)
            break
        accept_text(source[position:marker])
        found = TAG_PATTERN.match(source, marker)
        if found is None:
            raise VerificationError(f"malformed SGM markup at decoded index {marker}")
        is_close = bool(found.group(1))
        name = found.group(2).upper()
        remainder = found.group(3).strip()
        is_empty = remainder.endswith("/")
        was_in_text = "TEXT" in tag_stack
        if is_close:
            if is_empty or not tag_stack or tag_stack[-1] != name:
                raise VerificationError(f"unbalanced closing SGM tag {name}")
            if was_in_text and name in STRUCTURE_NAMES:
                structure_events.append({"canonical_offset": len(projected_chars), "tag": name, "edge": "close"})
                structure_counts[name] += 1
            tag_stack.pop()
            if name == "TEXT":
                text_ends += 1
        elif not is_empty:
            if was_in_text and name in STRUCTURE_NAMES:
                structure_events.append({"canonical_offset": len(projected_chars), "tag": name, "edge": "open"})
                structure_counts[name] += 1
            tag_stack.append(name)
            if name == "TEXT":
                text_starts += 1
        position = found.end()
    if tag_stack or text_starts != 1 or text_ends != 1:
        raise VerificationError(f"invalid SGM/TEXT structure: {text_starts}/{text_ends}, stack={tag_stack}")
    return {
        "text": "".join(projected_chars),
        "mapping": coordinate_map,
        "source_length": source_coordinate,
        "structure_events": structure_events,
        "references": references,
        "structure_counts": structure_counts,
    }


def translate_span(scan: dict[str, Any], source_start: int, source_end: int) -> tuple[int, int]:
    if source_start < 0 or source_end < source_start or source_end >= scan["source_length"]:
        raise VerificationError(f"invalid source span [{source_start},{source_end}]")
    offsets = [scan["mapping"].get(index) for index in range(source_start, source_end + 1)]
    if any(offset is None for offset in offsets):
        raise VerificationError(f"source span outside TEXT [{source_start},{source_end}]")
    distinct = sorted(set(offsets))
    if distinct != list(range(distinct[0], distinct[-1] + 1)):
        raise VerificationError(f"discontinuous source span [{source_start},{source_end}]")
    return distinct[0], distinct[-1] + 1


def apf_span(node: ET.Element, scan: dict[str, Any], role: str) -> dict[str, Any]:
    raw_start, raw_end = node.get("START"), node.get("END")
    if raw_start is None or raw_end is None:
        raise VerificationError(f"{role} lacks APF coordinates")
    source_start, source_end = int(raw_start), int(raw_end)
    start, end = translate_span(scan, source_start, source_end)
    surface = "".join(node.itertext())
    if scan["text"][start:end] != surface:
        raise VerificationError(f"{role} APF/source mismatch at [{start},{end})")
    return {
        "start": start,
        "end": end,
        "text": surface,
        "source_start": source_start,
        "source_end_inclusive": source_end,
    }


def pair_relations(mentions: list[dict[str, Any]], span_name: str) -> Counter[str]:
    totals: Counter[str] = Counter()
    ordered = sorted(mentions, key=lambda item: (item[span_name]["start"], item[span_name]["end"], item["mention_id"]))
    for left_index, left in enumerate(ordered):
        left_start, left_end = left[span_name]["start"], left[span_name]["end"]
        for right in ordered[left_index + 1:]:
            right_start, right_end = right[span_name]["start"], right[span_name]["end"]
            if right_start >= left_end and (left_start, left_end) != (right_start, right_end):
                break
            if (left_start, left_end) == (right_start, right_end):
                totals["same_range_duplicate"] += 1
            elif ((left_start <= right_start and right_end <= left_end) or
                  (right_start <= left_start and left_end <= right_end)):
                totals["nested"] += 1
            elif max(left_start, right_start) < min(left_end, right_end):
                totals["partial_crossing"] += 1
    return totals


def reconstruct_source_record(apf_path: Path, corpus_root: Path) -> tuple[dict[str, Any], dict[str, Counter[str]]]:
    stem = apf_path.name.removesuffix(".apf.xml")
    sgm_path = apf_path.with_name(stem + ".sgm")
    if not sgm_path.is_file() or sgm_path.is_symlink():
        raise VerificationError(f"missing ordinary SGM pair for {apf_path}")
    scan = scan_sgm(sgm_path.read_bytes())
    if "<" in scan["text"] or ">" in scan["text"]:
        raise VerificationError(f"canonical text conflicts with inline syntax: {sgm_path}")
    try:
        root = ET.fromstring(apf_path.read_bytes())
    except (OSError, ET.ParseError) as exc:
        raise VerificationError(f"invalid APF XML {apf_path}: {exc}") from exc
    docs = root.findall("document")
    if len(docs) != 1 or docs[0].get("DOCID") != stem:
        raise VerificationError(f"APF document identity mismatch: {apf_path}")
    genre = apf_path.parent.parent.name
    mentions: list[dict[str, Any]] = []
    type_counts: Counter[str] = Counter()
    label_counts: Counter[str] = Counter()
    for entity in docs[0].findall("entity"):
        label, entity_id = entity.get("TYPE"), entity.get("ID")
        if label not in LABELS or not entity_id:
            raise VerificationError(f"unsupported source entity {entity_id!r}/{label!r}")
        for mention in entity.findall("entity_mention"):
            mention_type, mention_id = mention.get("TYPE"), mention.get("ID")
            head_node = mention.find("./head/charseq")
            extent_node = mention.find("./extent/charseq")
            if mention_type not in MENTION_TYPES or not mention_id or head_node is None or extent_node is None:
                raise VerificationError(f"invalid source mention in {apf_path}")
            mentions.append({
                "mention_id": mention_id,
                "entity_id": entity_id,
                "mention_type": mention_type,
                "label": label,
                "head": apf_span(head_node, scan, "head"),
                "extent": apf_span(extent_node, scan, "extent"),
            })
            type_counts[mention_type] += 1
            label_counts[label] += 1
    mentions.sort(key=lambda item: (item["head"]["start"], item["head"]["end"], item["label"], item["mention_id"]))
    grouped: dict[tuple[int, int, str], list[dict[str, Any]]] = defaultdict(list)
    for mention in mentions:
        grouped[(mention["head"]["start"], mention["head"]["end"], mention["label"])].append(mention)
    targets: list[dict[str, Any]] = []
    for number, ((start, end, label), sources) in enumerate(sorted(grouped.items()), start=1):
        targets.append({
            "target_id": f"{stem}::target-{number:04d}",
            "label": label,
            "start": start,
            "end": end,
            "text": scan["text"][start:end],
            "source_mentions": sources,
        })
    target_surrogates = [
        {"mention_id": target["target_id"], "span": {"start": target["start"], "end": target["end"]}}
        for target in targets
    ]
    if pair_relations(target_surrogates, "span"):
        raise VerificationError(f"non-flat recognition targets in {stem}")
    record = {
        "schema_version": SOURCE_SCHEMA,
        "sample_id": f"ace2005-zh-{genre}-{stem}",
        "doc_id": stem,
        "genre": genre,
        "text": scan["text"],
        "source_mentions": mentions,
        "recognition_targets": targets,
        "structure_boundaries": scan["structure_events"],
        "source": {
            "sgm": sgm_path.relative_to(corpus_root).as_posix(),
            "apf": apf_path.relative_to(corpus_root).as_posix(),
        },
    }
    return record, {
        "mention_types": type_counts,
        "labels": label_counts,
        "head": pair_relations(mentions, "head"),
        "extent": pair_relations(mentions, "extent"),
        "references": scan["references"],
        "structure": scan["structure_counts"],
    }


def expected_manifest(records: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(records, key=lambda item: (GENRE_RANK[item["genre"]], item["doc_id"]))
    random.Random(42).shuffle(ordered)
    return {
        "schema_version": SPLIT_SCHEMA,
        "seed": 42,
        "algorithm": "sort_by_genre_order_and_doc_id_then_random.Random(seed).shuffle_then_slice_443_95_95",
        "genre_order": list(GENRES),
        "training": [record["doc_id"] for record in ordered[:443]],
        "validation": [record["doc_id"] for record in ordered[443:538]],
        "test": [record["doc_id"] for record in ordered[538:]],
    }


def newline_run_events(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    cursor = 0
    while cursor < len(text):
        if text[cursor] not in "\r\n":
            cursor += 1
            continue
        count = 0
        while cursor < len(text) and text[cursor] in "\r\n":
            if text[cursor:cursor + 2] == "\r\n":
                cursor += 2
            else:
                cursor += 1
            count += 1
        if count >= 2:
            events.append({"canonical_offset": cursor, "tag": "LINE_BREAK_RUN", "edge": "after", "logical_breaks": count})
    return events


def normalization_map(text: str) -> tuple[str, list[int]]:
    before = [0] * (len(text) + 1)
    kept: list[str] = []
    for index, character in enumerate(text):
        before[index] = len(kept)
        if character not in "\r\n":
            kept.append(character)
    before[len(text)] = len(kept)
    return "".join(kept), before


def project_hard_boundaries(text: str, events: list[dict[str, Any]]) -> tuple[list[int], list[dict[str, Any]]]:
    _, offsets = normalization_map(text)
    sorted_events = sorted(events, key=lambda item: (item["canonical_offset"], item["tag"], item["edge"]))
    projected: list[dict[str, Any]] = []
    seen: set[tuple[int, str, str]] = set()
    for event in sorted_events:
        old_position = event.get("canonical_offset")
        if not isinstance(old_position, int) or isinstance(old_position, bool) or not 0 <= old_position <= len(text):
            raise VerificationError(f"bad boundary event {event!r}")
        key = (offsets[old_position], event["tag"], event["edge"])
        if key not in seen:
            projected.append({"position": key[0], "source": key[1], "edge": key[2]})
            seen.add(key)
    return sorted({item["position"] for item in projected}), projected


def encode_annotation(text: str, entities: list[dict[str, Any]]) -> str:
    chunks: list[str] = []
    cursor = 0
    for entity in entities:
        start, end, label = entity["start"], entity["end"], entity["label"]
        if start < cursor or end <= start or text[start:end] != entity["text"]:
            raise VerificationError("invalid entity while independently encoding annotation")
        chunks.extend((text[cursor:start], f"<{label}>", text[start:end], f"</{label}>"))
        cursor = end
    chunks.append(text[cursor:])
    return "".join(chunks)


def decode_annotation(annotation: str) -> tuple[str, list[dict[str, Any]]]:
    plain_parts: list[str] = []
    entities: list[dict[str, Any]] = []
    plain_length = 0
    active: tuple[str, int] | None = None
    cursor = 0
    for match in INLINE_TOKEN.finditer(annotation):
        literal = annotation[cursor:match.start()]
        if "<" in literal or ">" in literal:
            raise VerificationError("malformed inline literal")
        plain_parts.append(literal)
        plain_length += len(literal)
        token, label = match.group(0), match.group(1)
        if label not in ENTITY_TAGS:
            raise VerificationError(f"unknown inline entity label {label}")
        if token.startswith("</"):
            if active is None or active[0] != label or active[1] == plain_length:
                raise VerificationError("unmatched or empty inline close")
            plain = "".join(plain_parts)
            entities.append({"label": label, "start": active[1], "end": plain_length, "text": plain[active[1]:plain_length]})
            active = None
        else:
            if active is not None:
                raise VerificationError("nested inline entity")
            active = (label, plain_length)
        cursor = match.end()
    tail = annotation[cursor:]
    if "<" in tail or ">" in tail or active is not None:
        raise VerificationError("unfinished inline annotation")
    plain_parts.append(tail)
    return "".join(plain_parts), entities


def split_offsets(text: str, hard: list[int]) -> list[int]:
    boundaries = {0, len(text), *hard}
    cursor = 0
    while cursor < len(text):
        boundary: int | None = None
        if text[cursor] in "。！？!?":
            boundary = cursor + 1
            while boundary < len(text) and text[boundary] in "。！？!?":
                boundary += 1
        elif text[cursor] == "…":
            end = cursor
            while end < len(text) and text[end] == "…":
                end += 1
            if end - cursor >= 2:
                boundary = end
        elif text[cursor] == ".":
            end = cursor
            while end < len(text) and text[end] == ".":
                end += 1
            if end - cursor >= 3:
                boundary = end
        if boundary is None:
            cursor += 1
            continue
        while boundary < len(text) and text[boundary] in TRAILING:
            boundary += 1
        boundaries.add(boundary)
        cursor = boundary
    return sorted(boundaries)


def experiment_records(source: dict[str, Any], split: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    normalized_text, old_to_new = normalization_map(source["text"])
    events = list(source["structure_boundaries"]) + newline_run_events(source["text"])
    hard_positions, hard_events = project_hard_boundaries(source["text"], events)
    targets: list[dict[str, Any]] = []
    for original in source["recognition_targets"]:
        start = old_to_new[original["start"]]
        end = old_to_new[original["end"]]
        surface = original["text"].replace("\r", "").replace("\n", "")
        if normalized_text[start:end] != surface or end <= start:
            raise VerificationError(f"normalization span failure {original['target_id']}")
        targets.append({
            "target_id": original["target_id"], "label": original["label"],
            "start": start, "end": end, "text": surface,
            "source_mentions": original["source_mentions"],
        })
    normalized = {
        "schema_version": NORMALIZED_SCHEMA,
        "sample_id": source["sample_id"],
        "doc_id": source["doc_id"],
        "genre": source["genre"],
        "split": split,
        "text": normalized_text,
        "hard_boundary_positions": hard_positions,
        "hard_boundary_events": hard_events,
        "recognition_targets": targets,
    }
    boundaries = split_offsets(normalized_text, hard_positions)
    for target in targets:
        if any(target["start"] < boundary < target["end"] for boundary in boundaries[1:-1]):
            raise VerificationError(f"sentence boundary cuts {target['target_id']}")
    sentences: list[dict[str, Any]] = []
    serial = 0
    for start, end in zip(boundaries, boundaries[1:]):
        if end <= start:
            continue
        serial += 1
        local: list[dict[str, Any]] = []
        for target in targets:
            if start <= target["start"] and target["end"] <= end:
                local.append({
                    "target_id": target["target_id"], "label": target["label"],
                    "start": target["start"] - start, "end": target["end"] - start,
                    "text": target["text"], "source_mentions": target["source_mentions"],
                })
        sentence_text = normalized_text[start:end]
        annotation = encode_annotation(sentence_text, local)
        decoded_text, decoded_entities = decode_annotation(annotation)
        bare_local = [{key: entity[key] for key in ("label", "start", "end", "text")} for entity in local]
        if decoded_text != sentence_text or decoded_entities != bare_local:
            raise VerificationError(f"inline round-trip failure {source['doc_id']}::{serial}")
        sentences.append({
            "schema_version": SENTENCE_SCHEMA,
            "sample_id": f"{source['doc_id']}::sent-{serial:04d}",
            "doc_id": source["doc_id"], "genre": source["genre"], "split": split,
            "sentence_index": serial, "document_start": start, "document_end": end,
            "text": sentence_text, "annotation": annotation, "entities": local,
        })
    if sum(len(sentence["entities"]) for sentence in sentences) != len(targets):
        raise VerificationError(f"sentence target conservation failed for {source['doc_id']}")
    return normalized, sentences


def read_json_file(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf") or b"\r" in raw or not raw.endswith(b"\n"):
        raise VerificationError(f"non-canonical JSON file encoding: {path}")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VerificationError(f"invalid JSON file {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise VerificationError(f"expected JSON object: {path}")
    return value


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf") or b"\r" in raw or not raw.endswith(b"\n"):
        raise VerificationError(f"non-canonical JSONL encoding: {path}")
    records: list[dict[str, Any]] = []
    for number, line in enumerate(raw.split(b"\n")[:-1], start=1):
        if not line:
            raise VerificationError(f"blank JSONL record {path}:{number}")
        try:
            value = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VerificationError(f"invalid JSONL {path}:{number}: {exc}") from exc
        if not isinstance(value, dict):
            raise VerificationError(f"non-object JSONL record {path}:{number}")
        records.append(value)
    return records


def require_equal(actual: Any, expected: Any, label: str) -> None:
    if actual != expected:
        raise VerificationError(f"{label} mismatch")


def verify(
    corpus_root: Path,
    source_zip: Path,
    dataset_dir: Path,
    report_path: Path,
    builder_path: Path,
) -> dict[str, Any]:
    if file_hash(source_zip) != EXPECTED_ZIP_HASH:
        raise VerificationError("frozen source ZIP hash mismatch")
    actual_source = read_jsonl(dataset_dir / "source_master.jsonl")
    actual_manifest = read_json_file(dataset_dir / "split_manifest.json")
    actual_normalized = read_jsonl(dataset_dir / "normalized_documents.jsonl")
    actual_sentences = {split: read_jsonl(dataset_dir / f"{split}.jsonl") for split in EXPECTED_SPLIT_DOCS}

    apfs: list[Path] = []
    for genre in GENRES:
        directory = corpus_root / "data" / "Chinese" / genre / "adj"
        if not directory.is_dir():
            raise VerificationError(f"missing corpus directory {directory}")
        apfs.extend(sorted(directory.glob("*.apf.xml")))
    expected_source: list[dict[str, Any]] = []
    genres: Counter[str] = Counter()
    type_counts: Counter[str] = Counter()
    label_counts: Counter[str] = Counter()
    head_counts: Counter[str] = Counter()
    extent_counts: Counter[str] = Counter()
    references: Counter[str] = Counter()
    structure_counts: Counter[str] = Counter()
    for apf in apfs:
        record, stats = reconstruct_source_record(apf, corpus_root)
        expected_source.append(record)
        genres[record["genre"]] += 1
        type_counts.update(stats["mention_types"])
        label_counts.update(stats["labels"])
        head_counts.update(stats["head"])
        extent_counts.update(stats["extent"])
        references.update(stats["references"])
        structure_counts.update(stats["structure"])
    expected_source.sort(key=lambda item: (GENRE_RANK[item["genre"]], item["doc_id"]))
    require_equal(len(expected_source), 633, "source document count")
    require_equal(dict(genres), EXPECTED_GENRES, "genre counts")
    require_equal(dict(type_counts), EXPECTED_TYPES, "mention type counts")
    require_equal(dict(label_counts), EXPECTED_LABELS, "label counts")
    require_equal(sum(type_counts.values()), EXPECTED_SOURCE, "source identity count")
    require_equal(sum(len(record["recognition_targets"]) for record in expected_source), EXPECTED_TARGETS, "recognition target count")
    require_equal({key: head_counts[key] for key in EXPECTED_HEAD}, EXPECTED_HEAD, "head relation counts")
    require_equal({key: extent_counts[key] for key in EXPECTED_EXTENT}, EXPECTED_EXTENT, "extent relation counts")
    require_equal(actual_source, expected_source, "source master")

    manifest = expected_manifest(expected_source)
    require_equal(actual_manifest, manifest, "split manifest")
    all_ids = [doc_id for split in EXPECTED_SPLIT_DOCS for doc_id in manifest[split]]
    if len(all_ids) != 633 or len(set(all_ids)) != 633:
        raise VerificationError("split manifest is not a disjoint cover")
    source_by_id = {record["doc_id"]: record for record in expected_source}
    if set(all_ids) != set(source_by_id):
        raise VerificationError("split manifest document universe mismatch")

    expected_normalized: list[dict[str, Any]] = []
    expected_sentences: dict[str, list[dict[str, Any]]] = {split: [] for split in EXPECTED_SPLIT_DOCS}
    split_source: Counter[str] = Counter()
    split_targets: Counter[str] = Counter()
    split_genres: dict[str, Counter[str]] = {split: Counter() for split in EXPECTED_SPLIT_DOCS}
    split_types: dict[str, Counter[str]] = {split: Counter() for split in EXPECTED_SPLIT_DOCS}
    split_labels: dict[str, Counter[str]] = {split: Counter() for split in EXPECTED_SPLIT_DOCS}
    for split in EXPECTED_SPLIT_DOCS:
        for doc_id in manifest[split]:
            source = source_by_id[doc_id]
            split_source[split] += len(source["source_mentions"])
            split_targets[split] += len(source["recognition_targets"])
            split_genres[split][source["genre"]] += 1
            split_types[split].update(mention["mention_type"] for mention in source["source_mentions"])
            split_labels[split].update(mention["label"] for mention in source["source_mentions"])
            normalized, sentences = experiment_records(source, split)
            expected_normalized.append(normalized)
            expected_sentences[split].extend(sentences)
    require_equal(dict(split_source), EXPECTED_SPLIT_SOURCE, "split source counts")
    require_equal(dict(split_targets), EXPECTED_SPLIT_TARGETS, "split target counts")
    for split in EXPECTED_SPLIT_DOCS:
        if any(split_types[split][kind] == 0 for kind in MENTION_TYPES):
            raise VerificationError(f"split {split} lacks a mention type")
        if any(split_labels[split][label] == 0 for label in LABELS):
            raise VerificationError(f"split {split} lacks an entity label")
    require_equal(actual_normalized, expected_normalized, "normalized document records")
    for split in EXPECTED_SPLIT_DOCS:
        require_equal(actual_sentences[split], expected_sentences[split], f"{split} sentence records")

    identity_count = sum(
        len(target["source_mentions"])
        for document in expected_normalized
        for target in document["recognition_targets"]
    )
    sentence_target_count = sum(
        len(sentence["entities"])
        for split in EXPECTED_SPLIT_DOCS
        for sentence in expected_sentences[split]
    )
    require_equal(identity_count, EXPECTED_SOURCE, "source identity conservation")
    require_equal(sentence_target_count, EXPECTED_TARGETS, "sentence target conservation")
    mention_ids = [
        mention["mention_id"]
        for document in expected_normalized
        for target in document["recognition_targets"]
        for mention in target["source_mentions"]
    ]
    if len(mention_ids) != len(set(mention_ids)):
        raise VerificationError("source mention identity duplicated across recognition targets")

    compared_files = [
        "README.md", "source_master.jsonl", "split_manifest.json",
        "normalized_documents.jsonl", "training.jsonl", "validation.jsonl", "test.jsonl",
    ]
    with tempfile.TemporaryDirectory(prefix="ace-head-entity-verify-") as temp_name:
        temp = Path(temp_name)
        regenerated = temp / "dataset"
        regenerated_report = temp / "build_report.json"
        result = subprocess.run(
            [
                sys.executable, str(builder_path), "--corpus-root", str(corpus_root),
                "--source-zip", str(source_zip), "--output-dir", str(regenerated),
                "--report", str(regenerated_report),
            ],
            capture_output=True, text=True, encoding="utf-8",
        )
        if result.returncode != 0:
            raise VerificationError(f"builder regeneration failed: {result.stderr.strip()}")
        for name in compared_files:
            if (regenerated / name).read_bytes() != (dataset_dir / name).read_bytes():
                raise VerificationError(f"builder regeneration differs for {name}")

    output_hashes = {
        name: file_hash(dataset_dir / name)
        for name in compared_files
    }
    sentence_count = sum(len(items) for items in expected_sentences.values())
    with_entity = sum(bool(item["entities"]) for items in expected_sentences.values() for item in items)
    report = {
        "schema_version": REPORT_SCHEMA,
        "status": "ACCEPTED",
        "source": {
            "corpus": "source_datasets/ace_2005_Chinese_raw/ace_2005_Chinese",
            "zip": "source_datasets/ace_2005_Chinese.zip",
            "zip_sha256": EXPECTED_ZIP_HASH,
        },
        "source_layer": {
            "documents": 633,
            "source_identities": EXPECTED_SOURCE,
            "mention_types": dict(type_counts),
            "labels": dict(label_counts),
            "head_exact_matches": f"{EXPECTED_SOURCE}/{EXPECTED_SOURCE}",
            "head_relations": EXPECTED_HEAD,
            "extent_relations": EXPECTED_EXTENT,
        },
        "recognition_layer": {
            "targets": EXPECTED_TARGETS,
            "normalized_document_round_trip": f"{EXPECTED_TARGETS}/{EXPECTED_TARGETS}",
            "sentence_local_round_trip": f"{EXPECTED_TARGETS}/{EXPECTED_TARGETS}",
            "annotation_parse_matches": f"{EXPECTED_TARGETS}/{EXPECTED_TARGETS}",
            "source_identities_traceable": f"{EXPECTED_SOURCE}/{EXPECTED_SOURCE}",
            "target_drop": 0,
            "target_invention": 0,
        },
        "split": {
            "documents": EXPECTED_SPLIT_DOCS,
            "genres": {split: {genre: split_genres[split][genre] for genre in GENRES} for split in EXPECTED_SPLIT_DOCS},
            "source_mentions": dict(split_source),
            "recognition_targets": dict(split_targets),
            "mention_types": {split: {kind: split_types[split][kind] for kind in MENTION_TYPES} for split in EXPECTED_SPLIT_DOCS},
            "source_labels": {split: {label: split_labels[split][label] for label in LABELS} for split in EXPECTED_SPLIT_DOCS},
            "document_overlap": 0,
            "sentence_leakage": 0,
        },
        "sentences": {
            "total": sentence_count,
            "with_entities": with_entity,
            "without_entities": sentence_count - with_entity,
            "whitespace_only": sum(
                not item["text"].strip()
                for items in expected_sentences.values()
                for item in items
            ),
        },
        "independent_checks": {
            "raw_sgm_apf_recomputed": True,
            "converter_code_imported": False,
            "deterministic_regeneration_byte_identical": True,
            "character_references": dict(references),
            "structure_tag_edges": dict(structure_counts),
        },
        "outputs": output_hashes,
        "experiment_boundary": {
            "creator_run_performed": False,
            "creator_core_modified_by_this_task": False,
            "adapter_or_validator_created": False,
        },
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_bytes((compact_json(report) + "\n").encode("utf-8"))
    return report


def defaults() -> tuple[Path, Path, Path, Path, Path]:
    root = Path(__file__).resolve().parents[3]
    return (
        root / "source_datasets" / "ace_2005_Chinese_raw" / "ace_2005_Chinese",
        root / "source_datasets" / "ace_2005_Chinese.zip",
        root / "datasets" / "ace2005_chinese_head_entity_mentions",
        root / "data_process" / "ace2005" / "reports" / "head_entity_verification_report.json",
        root / "data_process" / "ace2005" / "scripts" / "build_ace_head_entity_mentions.py",
    )


def main(argv: Iterable[str] | None = None) -> int:
    corpus, source_zip, dataset, report, builder = defaults()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-root", type=Path, default=corpus)
    parser.add_argument("--source-zip", type=Path, default=source_zip)
    parser.add_argument("--dataset-dir", type=Path, default=dataset)
    parser.add_argument("--report", type=Path, default=report)
    parser.add_argument("--builder", type=Path, default=builder)
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        result = verify(
            args.corpus_root.resolve(), args.source_zip.resolve(), args.dataset_dir.resolve(),
            args.report.resolve(), args.builder.resolve(),
        )
    except (VerificationError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"verification failed: {exc}", file=sys.stderr)
        return 2
    print(compact_json({
        "status": result["status"],
        "documents": result["source_layer"]["documents"],
        "source_identities": result["source_layer"]["source_identities"],
        "targets": result["recognition_layer"]["targets"],
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
