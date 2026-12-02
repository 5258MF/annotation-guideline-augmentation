# ACE 2005 Chinese Head-based Entity Mention Recognition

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
