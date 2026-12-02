# Validation and iteration

## Gold-free Validation execution

Validation execution is Gold-free and uses the trusted Dataset Validator.

Creator fixed code partitions Validation into deterministic contiguous shards. One fresh Annotation Runner child handles each shard. Only deterministic fan-in over Validator-passed shards can produce frozen merged Predictions for the trusted Dataset Evaluator.

An infrastructure or Plugin failure is **not** an F1=0 result. A complete semantic-empty prediction is a valid scored run and may legitimately score 0.

### Shard Validator loop

Exit 1 with a changed issue list remains inside the same shard Runner context. The Runner repairs its own Predictions and tries again.

Repeating the same non-empty normalized issue list is deterministic `no_progress`. Exit 2 is fatal.

- repeated `no_progress` with no prior scored version → `blocked`;
- repeated `no_progress` with a prior scored version → artifact-empty `completed → finalize`;
- fatal → `blocked`.

No partial merged Predictions, aggregate Validator Report or aggregate Execution Receipt are created for a terminal incomplete fan-out.

### Fan-in closure

Predictions become frozen only after the Gate:

1. independently replays every shard Validator;
2. verifies the deterministic shard manifest and exact coverage;
3. proves there are no missing, duplicate or overlapping records;
4. confirms that merged Predictions equal exact shard-order concatenation.

There is deliberately **no second whole-Validation Validator pass** after merge.

## Evaluation and Error Analysis

Evaluation is independently rerun from registered Unified Validation `public_output` and the frozen merged Predictions.

A failed Evaluator run is terminal: `blocked` without a prior scored version; otherwise `completed → finalize` with the invalid Evaluation Report registered.

The complete Error Report remains an orchestrator/Gate artifact. Revision Induction receives only a fixed run-local projection containing abstract patterns, diagnoses, opaque source-error IDs and Training investigation requests. The projection excludes sample IDs, Gold units, Prediction units, complete semantic-error objects and complete Validation Gold.

Error Analysis with no reliable revision trigger—no Training investigation request backed by an abstract pattern—finalizes directly instead of entering Revision Induction.

## Iteration policy

At most v0, v1 and v2 are allowed.

- v0 may proceed when valid/scored and diagnostics justify revision;
- v1 may continue only after at least 0.01 improvement over the prior best and with a diagnostic difference;
- v2 finalizes directly.

Every scored version must have a registered Skill, merged Predictions, aggregate Validator Report, sharded Execution Receipt and Evaluation Report.

Only the current trailing version may have no merged Validation artifacts, and only when shard-level terminal evidence deterministically proves `no_progress` and a prior scored version exists.

If no valid/scored version is registered, the build is blocked and cannot freeze or package.

## Finalize replay

Finalize selection is Registry-authoritative. It never trusts stored reports or the State best cache by themselves.

For every scored version, Finalize:

1. rebuilds that version's Validation fan-out from Registry authority;
2. replays the fixed Validator Harness independently on each shard;
3. verifies every shard receipt and terminal binding;
4. recomputes aggregate counts and exact merged Predictions;
5. requires the registered sharded Execution Receipt to equal that recomputation;
6. replays the fixed Evaluator Harness against registered Unified `public_output`;
7. compares the complete Evaluation Report exactly.

Tampering with shard evidence, merge output, metrics, counts, semantic errors or issues fails Finalize.

A trailing unscored current iteration must instead prove repeated identical non-empty shard issues with `terminal_decision=no_progress`. A trailing invalid Evaluation must be reproducible by Evaluator rerun. Both require completed history recording the corresponding `validation_execution` / `validation_evaluation → finalize` transition at the current iteration.

Recomputed best facts use higher metric wins; an exact tie chooses the earlier version. They must equal `State.iteration.best_version`, `best_metric` and `metric_name`. Mismatch fails closed rather than silently repairing State.

## Per-version provenance

Every version's evidence is resolved from the Artifact Registry at that exact iteration. `resolve_registered_artifact_for_iteration` requires exactly one artifact of each required kind with matching producer iteration.

Formal Audit authority comes only from `resolve_formal_audit_for_iteration`:

- iteration 0 → registered `rule_audit@0`;
- iteration N > 0 → registered `revised_rule_audit@N`;
- Formal Audit JSON iteration must match.

Skill provenance is byte-checked: its copied `dataset_validator.py` must equal the registered Dataset Validator, and its `validate_output.py` must equal the canonical Harness.

After selection, the fixed builder receives the Task Contract, Mechanical Manifest, selected Formal Audit, Validator and Harness again. The rebuilt Skill tree and compilation receipt must exactly equal the registered version before freeze or packaging.

## Revision Candidate authority

`creator-revision-candidates-v2` contains revision rows with exact top-level fields:

```text
revision_id
action
source_rule_id
candidate
error_pattern_refs
training_evidence_refs
```

For `add` and `replace`, `candidate` uses the same structured semantic-specification fields as initial induction:

```text
rule_id
rule_version
knowledge_kind
rule_kind
title
principle
decision_conditions
boundary_guidance
representative_examples
applicable_targets
```

The Revision Induction Gate locks identity before any Audit packet exists:

- `add` introduces a new safe rule ID at version 1;
- `replace` preserves the source rule ID at exactly source version + 1;
- `retire` carries no candidate object.

The Gate also enforces lineage against the Revision Dossier: every claimed pattern must be covered by cited Training evidence.

The Revision Auditor cannot rename a proposal. Canonical reduction requires an add to publish exactly the proposed identity and a replace to publish the locked source identity. Zero admitted deltas leave the previous Formal Audit byte-identical.

Published runtime semantic guidance is compiled only from admitted Formal Audit rules. Gold-relative reconstruction paths remain internal to Creator.

## Zero-Candidate closure

A zero-Candidate Revision Induction round may finalize only through structured, Training-backed closure.

`no_publishable_revision_findings` is not free text. Each row binds one reliable trigger `pattern_id` to:

- non-empty sorted unique `training_evidence_refs`;
- non-empty `reason`.

Every reliable Training investigation request must resolve to replayed Training evidence, and every trigger pattern must have exactly one corresponding no-publishable finding covered by the cited evidence.

Missing request evidence, missing trigger findings, unknown evidence IDs or findings for non-trigger patterns fail the Gate. If any Revision Candidate exists, the stage must advance to `revision_audit`. A validation or schema failure can never be converted into a zero-Candidate semantic conclusion.
