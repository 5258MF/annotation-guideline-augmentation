# Unified Prepared and Task Contract v1

## Dataset-side responsibility

Dataset providers perform Raw/Rich conversion and independent verification before Creator starts.

Creator accepts Unified Prepared Training and Validation as deterministic UTF-8 JSONL. Test remains user-side only.

Each Unified row uses exactly six ordered envelope fields:

```text
sample_id
input
gold
public_output
analysis_units
source
```

## What the Task Contract declares

The Dataset Task Contract describes mechanical structure and access:

- typed DSL nodes;
- target IDs;
- pointer roots;
- query fields and operations;
- `immutable_bindings`;
- mechanical `output_representation`.

It does **not** contain label definitions, semantic rules, scope prose, confidence or other annotation-policy metadata.

Query operations are mechanical capabilities only. Current generic operations include `count`, `aggregate`, `filter`, `representative_examples`, `crosstab` and `context`; a dataset enables only the subset listed in its Contract. Query batching and result projection are Creator transport features and do not add dataset semantics.

## Gold and output authority

`public_output` is the sole formal Evaluator Gold projection. The fixed Loader byte-copies registered Training/Validation and emits only Gold-free `validation_input` for runtime annotation.

The producer map formed by `immutable_bindings` and `output_representation` must cover every required `public_output` leaf exactly once, without ancestor/descendant overlap.

Optional source presence is bidirectional: when the source exists, its output must exist and match exactly; when absent, the output must also be absent. Optional parent status propagates to all descendants.

Every Training and Validation row must reconstruct its stored `public_output` exactly from canonical `gold` plus immutable `input` bindings.

## Analysis roles

`analysis_units` and canonical Gold are independent contract roles; neither is required to equal the other.

Published audited scope may cite only declared Task Contract field IDs whose resolved pointer lies under `/input/...`, because those are the fields visible to the Annotation Runner.
