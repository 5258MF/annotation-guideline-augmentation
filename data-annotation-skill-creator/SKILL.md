---
name: data-annotation-skill-creator
description: Build one dataset-specific Annotation Skill from five trusted inputs through fixed mechanical gates and a Training-only audited semantic workflow.
---

# Data Annotation Skill Creator

Build one dataset-specific Annotation Skill from five trusted inputs while keeping dataset semantics, AI semantic judgment and Creator mechanics in separate authority layers.

## What this Creator owns

The Creator accepts exactly five dataset-side inputs:

1. Unified Prepared Training
2. Unified Prepared Validation
3. trusted Dataset Validator Plugin
4. trusted Dataset Evaluator Plugin
5. Dataset Task Contract v1

The dataset provider owns Raw/Rich preparation and dataset-specific validity/scoring semantics. Creator never parses Raw data or guesses field meaning.

Semantic subagents discover, audit, apply and diagnose annotation knowledge. Fixed Creator code controls provenance, admissibility, State, Registry, deterministic handoffs and reproducibility.

Only `create` mode is supported.

## Workflow at a glance

```text
Five trusted inputs
  ↓
inventory → mechanical_setup
  ↓
rule_induction → rule_audit
  ↓
skill_assembly
  ↓
validation_execution → validation_evaluation
  ↓
semantic_error_analysis
  ↓
revision_induction → revision_audit
  ↓
skill_assembly → ...
  ↓
finalize → complete
```

Validation, evaluation and revision may also route directly to `finalize` when the fixed Gates establish the corresponding terminal condition.

Read `references/orchestration-and-state.md` before operating a build. Read `references/dataset-task-contract.md` when interpreting the five-input boundary and public-output mechanics.

## 1. Establish the fixed dataset boundary

Before any semantic AI work, the orchestrator performs:

```text
Registration
→ Unified Loader
→ Task Contract validation
→ Contract/Data reconstruction
→ Generic Training Query v3
→ creator-mechanical-manifest-v1
```

The Loader byte-copies registered Training and Validation and projects only Validation `input`. It never reads Test, repairs, filters, shuffles or reassigns records.

`public_output` is the sole Evaluator Gold projection. `gold` and `analysis_units` serve analysis roles and are not scoring authorities. Full Validation Gold and `public_output` never enter an AI handoff.

## 2. Delegate semantic work; do not perform it in the parent

Every semantic role is a real delegation boundary:

- `rule_induction` → one fresh independent `rule_inducer`
- `rule_audit` → one fresh independent `rule_auditor` per Candidate
- `validation_execution` → one fresh independent `annotation_runner` per deterministic Validation shard
- `semantic_error_analysis` → one fresh independent `error_analyst`
- `revision_induction` → one fresh independent `rule_inducer`
- `revision_audit` → one fresh independent `rule_auditor` per Revision subject

The parent orchestrator delegates the exact Creator-generated handoff through the current AI framework's native child/subagent/task mechanism. It does not perform the semantic role itself. If independent delegation is unavailable, the delegation contract is unsatisfied and the Run stops.

### Semantic repair stays with the semantic role

Every semantic child runs the Creator-provided read-only self-check before returning.

If self-check or the formal Gate rejects semantic output, the parent relays the mechanical errors but does not edit, rewrite, normalize or replace semantic content. Resume the same child when supported; otherwise delegate a fresh child of the same role against the same authority.

Audit authorization receipts remain stable during output repair. If the role cannot produce legal semantic output, the Run blocks. A mechanical/schema failure is never converted into a semantic “no finding.”

## 3. Use deterministic handoffs as authority

Ordinary semantic handoffs are deterministic protocol objects, not mutable prompt folders.

Their legal tree is rebuilt from authoritative State + Registry when created and again by the Stage Gate:

- `rule_induction` and `semantic_error_analysis`: exactly `input_manifest.json`, `TASK.md`, `references/output_contract.md`
- `revision_induction`: the same files plus exactly `revision_diagnostics.json`

Extra files/directories, byte drift or any symlink fail closed. The manifest has no wall-clock field and carries deterministic handoff/delegation identity. Run-local Query and Validator scratch are bound to that identity.

Audit and Validation fan-out use their own deterministic child authorities. See `references/orchestration-and-state.md` for packet trees, receipts and exact Gate behavior.

## 4. Induce and audit reusable semantic guidance

Rule Induction receives Training, Task Contract, Mechanical Manifest and Query v3. It proposes structured semantic specifications for unseen records rather than answer inventories.

The Candidate shape expresses annotation knowledge through fields such as:

- `rule_kind`
- `title`
- `principle`
- `decision_conditions`
- `boundary_guidance`
- `representative_examples`
- `applicable_targets`

The fixed schema validates structure. Whether a Candidate is genuinely semantic and generalizable remains the Rule Auditor's judgment.

Each Candidate receives an independent Auditor. The Auditor evaluates both Training support and generalization, then submits replayable observations over the complete Training population.

Fixed code derives classification:

```text
conflict present → counterexample
else support present → support
else → out_of_scope
```

The reducer applies minimum support `min(5, max(2, ceil(training_record_count / 20)))` and empirical precision `support/(support+counterexample)` with a 0.90 threshold. It may downgrade a verdict; it never upgrades one or invents semantic prose.

Publication additionally requires `generalization_assessment.status = generalizable`.

## 5. Compile the Formal Audit into the runtime Skill

Skill Assembly consumes only the Task Contract, Mechanical Manifest, current Formal Audit, trusted Validator and canonical Harness.

Only `accepted` / `accepted_with_scope` rules with a generalizable assessment are compiled. Rejected and needs-review rules publish no semantic guidance.

The builder deterministically organizes published semantic specifications into references appropriate to their rule type, including target-specific documents and, when present, boundary, disambiguation, composition, contextual-exception or cross-target guidance. `references/annotation_rules.md` is the index into those semantic rule documents.

`accepted_with_scope` adds the Auditor's final structured inclusion/exclusion guidance. Representative examples may be published as explanatory contrasts; they illustrate the semantic rule and do not define a closed vocabulary.

The runtime Skill includes only what an Annotation Runner needs: concise `SKILL.md`, semantic rule references, `references/output_format.md`, the fixed Validator Harness and the registered Dataset Validator. It contains no Evaluator, Gold, Training, Validation, State, evidence, reports or local paths.

See `references/annotation-skill-anatomy.md` for the publication boundary.

## 6. Execute Gold-free Validation as deterministic fan-out/fan-in

Validation Execution is orchestrator-owned fan-out/fan-in rather than one monolithic semantic child.

Creator partitions the Gold-free Validation input into deterministic contiguous shards. Each shard handoff binds the current Skill, Validation-input artifact, Dataset Validator, shard digest/boundaries, output paths, Validator CLI and read-only self-check.

Each shard is delegated to a fresh `annotation_runner`. Runner technique is deliberately not prescribed: direct reasoning, batching, helper code, regexes, lexicons or other local tools are allowed when they implement the published Skill rather than invent a Validation-derived semantic authority.

Validator exit-1 repair stays inside the same delegated shard Runner until that shard terminates. Passed shards remain closed while another shard is repaired.

Validation succeeds only after fixed code independently replays every shard Validator, proves exact full-population coverage and verifies deterministic shard-order merge. The merged Predictions are **not** sent through a second whole-Validation Validator pass.

A shard `no_progress` produces no partial merged artifacts. With a prior scored version the stage may route to Finalize; otherwise it blocks. A fatal shard blocks.

See `references/validation-and-iteration.md` for iteration and Finalize rules.

## 7. Evaluate, diagnose and revise only when evidence supports it

The trusted Dataset Evaluator scores frozen merged Predictions against Unified Validation `public_output`.

Semantic Error Analysis may use Evaluation differences as immutable diagnostic facts, but Validation differences are never Revision evidence. The Error Analyst identifies reusable failure patterns and requests Training investigations.

Revision Induction re-establishes any proposed change from Training and uses the same structured semantic-specification shape as initial induction. Deltas are only `add`, `replace` or `retire`, and every publishable add/replace is independently audited again.

v0 may continue only when valid; v1 needs at least 0.01 improvement over the prior best to continue; v2 finalizes directly.

## 8. Finalize from replayed authority

Finalize selects only registered, independently replayable versions. For every scored version it rebuilds the Validation fan-out authority, replays each shard Validator, rechecks deterministic merge and then replays the Evaluator.

No valid/scored version means nothing may be frozen or packaged.

## Fixed commands

Use the bundled commands only through the fixed scripts:

```powershell
python -B -m scripts.initialize_run --workspace <run> --build-id <name> \
  --task-contract <path> --validator <path> --evaluator <path> \
  --training <path> --validation <path>
python -B -m scripts.mechanical_setup --help
python -B -m scripts.quick_validate <skill> --json
python -B -m scripts.validate_build_controls <run> <skill>
```

Run-local input snapshots and intermediate artifacts have no content-hash
identity requirement. The final annotation Skill build summary omits SHA-256 by
default.
