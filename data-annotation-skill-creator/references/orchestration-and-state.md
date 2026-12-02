# Orchestration and state v4

## Core State model

New Runs use `creator-build-state-v4`, Registry v3 and mode `create` only.
The active graph is:

```text
inventory → mechanical_setup → rule_induction → rule_audit → skill_assembly
→ validation_execution → validation_evaluation → semantic_error_analysis
→ revision_induction → revision_audit → skill_assembly
→ finalize → complete
```

Conditional validation/evaluation/revision exits may go directly to
`finalize`. State statuses remain `active`, `paused_for_handoff`, `blocked`
and `complete`; protocol classifications are report facts only. The fixed
Artifact Registry controls every handoff. Candidate auditor shards are
run-local diagnostics and never become separate State stages or artifacts.

## Stage admission and mutation

Every submitted Stage Result, including `status=blocked` and a result with
non-empty `unresolved_questions`, passes schema validation and the same fixed
stage Gate before State or Registry mutation. `unresolved` is not a Stage
Result status, and a blocked submission normally carries the exact stage
artifact set. Validation Execution is the deliberate exception: if shard
replay proves terminal `no_progress` or `fatal` before a complete fan-in exists,
it produces no partial merged artifacts. A Validator exit 1 whose normalized
issue list changed remains inside that shard Runner's repair loop. Repeated
exit 1 (`no_progress`) terminates `validation_execution` as `blocked` when no
scored version exists, or as artifact-empty `completed → finalize` when a prior
valid version exists. Fatal shard termination blocks.

## Framework-native subagent delegation for semantic stages

Semantic output is not admissible merely because files on disk satisfy their
content schemas. `rule_induction`, `semantic_error_analysis` and
`revision_induction` each use a deterministic
`handoff_id = f(build_id, stage, iteration, role)` and `delegation_id`. The
parent orchestrator MUST pass that exact handoff to a fresh independent
subagent using the current AI framework's native subagent/child-agent/task
delegation capability; the parent MUST NOT perform the semantic role itself.
If the framework cannot supply an independent subagent, the delegation contract
is unsatisfied and the run stops.

### Semantic recovery ownership

Semantic artifacts remain owned by that delegated role during recovery. Every
semantic child runs the Creator-provided read-only self-check before returning.
If self-check or the formal Gate rejects the output, the orchestrator may relay
the exact mechanical errors and resume or re-delegate the same semantic role,
but it must not rewrite verdict prose, audited scope, observations, diagnoses,
patterns, revision evidence, Candidates, or no-publishable findings. Audit
invocation receipts remain stable across such output repair. If the semantic
role cannot produce legal output, the run blocks rather than converting a
validation failure into a semantic "no finding".

### Ordinary semantic handoff exactness

The ordinary semantic handoff itself has one deterministic authority:
`build_expected_semantic_handoff(State, Registry)`. There is no timestamp or
other non-deterministic field in its manifest. The legal tree is exactly
`input_manifest.json` + `TASK.md` + `references/output_contract.md` for Rule
Induction and Semantic Error Analysis, and those files plus
`revision_diagnostics.json` for Revision Induction. Creation writes that
tree from the authority and the Stage Gate reconstructs and compares it again
before semantic admission. Exact file set,
exact bytes, expected directory set and total
symlink freedom are all required, so keeping `stage/iteration/role/handoff_id`
unchanged cannot mask altered `allowed_artifacts`, TASK instructions, revision
diagnostics or injected files.

### Audit subject delegation

Audit stages apply the same rule independently to every Candidate/Revision
subject. Creator deterministically binds stage, attempt iteration, `subject_id`,
`packet_id`, child handoff and a Creator-owned `auditor_invocation.json`
authorization receipt. Every legal subject receives a distinct deterministic
delegation ID and MUST be assigned to a fresh `rule_auditor` subagent.
`collect-audits` refuses to reduce/publish until every manifest subject has its
valid receipt and exact required outputs. Invocation IDs remain build-wide
unique Creator authorization facts.

### Validation shard delegation

Validation Execution uses a separate fixed fan-out authority rather than one
ordinary semantic handoff. Creator deterministically partitions the registered
Gold-free Validation input into contiguous shards, binds each shard to the
current Skill and Dataset Validator, and emits one exact `annotation_runner`
handoff per shard. Each shard has its own deterministic delegation ID and Runner
scratch. The orchestrator may choose scheduling order or concurrency, but it
must not annotate records itself or replace the Skill's semantic authority.
Fixed fan-in independently replays each shard Validator, requires exact coverage
with no gaps or overlaps, and merges only when every shard is complete. Passed
shards are not reopened because a different shard needs repair.

Validator exit 1 with a changed normalized issue list is a deliberate exception
to *new delegation*: repair stays inside the same delegated shard
`annotation_runner` child and accumulates attempts in that shard's fixed
Execution Receipt. The Artifact Access Policy and deterministic handoff/packet
trees are protocol boundaries, not operating-system sandboxes.

## Gate-owned routing

Stage-specific blocked conditions are locked by the Gates: Rule Induction may
block only without Candidates and with non-empty
`no_generalizable_pattern_findings`; Rule Audit may block only with zero
publishable rules; a valid Evaluation can never block; Semantic Error
Analysis never blocks (it routes on the reliable-revision-trigger fact); a
Revision Audit result can never block — the Gate derives routing from the
canonical reducer (`admitted delta > 0` must continue to `skill_assembly`,
zero admitted deltas must finalize). Fixed infrastructure stages
(`inventory`, `mechanical_setup`, `skill_assembly`, `finalize`, audit packet
preparation/authorization) never submit blocked results; they abort with State and
Registry unchanged.

## Current Formal Audit authority

All consumers that need the current semantic rule state resolve it through
the single authority `formal_audit_authority.resolve_current_formal_audit()`:
iteration 0 reads the registered `rule_audit`, any iteration N > 0 reads the
registered `revised_rule_audit`; State pointer, Registry artifact type,
Registry producer iteration and the Formal Audit JSON iteration must all
agree or the resolution fails closed. No code may scan the Registry or an
iterations directory to pick a "latest" audit. Reducers stay pure functions.

## Revision attempt iteration ownership

For a Revision Audit attempt, `base_iteration` is `State.iteration.current`
(the materialized Skill / current Formal Audit version) and
`attempt_iteration = base_iteration + 1`. With at least one admitted delta,
both the `revision_audit` and the completed revised Formal Audit register at
`attempt_iteration` and State advances to `attempt_iteration`. With zero
admitted deltas only the `revision_audit` registers (at `attempt_iteration`),
the revised audit remains the canonical Gate recomputation equal to the
previous current audit, and State stays at `base_iteration`; the Gate
certifies this through `gate_facts.artifact_producer_iteration`, which
`advance()` uses for registration and history.

## Auditor fan-out lifecycle

Each audit shard has an exact deterministic four-file `input/` packet plus a
child handoff directory (`handoffs/<stage>-v<attempt>/<subject-id>/` with
`TASK.md`, contract/mechanical-manifest snapshots, the subject-bound
`snapshots/query_access.json`, and the byte-identical `agents/rule-auditor.md`).
`snapshots/query_access.json` is the single machine-readable Auditor Query
authority and binds the exact delegation ID, request/result directories and name
patterns. `prepare-audits` runs only in `rule_audit` or
`revision_audit` state, regenerates every packet deterministically, writes
each child handoff byte-exactly and emits the run-local
`diagnostics/audits/v<attempt>/fanout_manifest.json` fixing the exact legal
subject set (stage, iterations, subject identity, packet id, shard path,
child handoff path — no invocation IDs, no verdicts).

`authorize-audit` validates against the manifest and State before committing:
subject membership, packet regeneration, child-handoff bytes, empty
`execution/` and `output/` directories, symlink freedom and build-wide ID
legality, then atomically creates exactly one invocation receipt. The parent
then delegates that subject handoff through the current framework's native
subagent mechanism. `collect-audits` accepts only manifest-declared shards,
requires the exact execution/output file sets with per-file symlink checks,
revalidates each packet and receipt, verifies verdict↔receipt↔candidate
identity, enforces build-wide invocation uniqueness and runs the canonical reducers
to emit the Formal Audit artifacts and a draft Stage Result;
`advance()` remains the sole Gate/registration/State authority.

Historical invocation identity comes from registered `rule_audit.rules[]`
plus registered `revision_audit.revisions[]` only (never from
`revised_rule_audit`), read fail-closed with per-row deduplication before any
ID set is formed. Current-side identity is scoped to the active fan-out only:
the `fanout_manifest.json` of the resolved `AuditContext` lists the legal
shards, and authorize/collect read receipts from those shard directories alone;
an orphan or malformed receipt outside the current manifest never blocks a
delegation. All iteration/path facts (base iteration, attempt iteration, packet
root `diagnostics/audits/v<attempt>/`, manifest path and child-handoff root)
resolve through one `AuditContext`; consumers never re-derive them.

Every audit child handoff (`rule_audit` and `revision_audit`) is verified by
one exactness check at four boundaries — prepare, authorize, collect and the
Stage Gate (`_audit_gate` / `_revision_gate`): the exact file set
(`TASK.md`, contract snapshot, mechanical-manifest snapshot,
`snapshots/query_access.json`, byte-identical `agents/rule-auditor.md`), the exact directory set
(`snapshots/`, `agents/`), byte-for-byte regeneration equality and total
symlink freedom. Extra files or directories are rejected as injection.

Auditors reach Training exclusively through the
workspace-bound, delegation-bound Query v3 CLI declared by
`snapshots/query_access.json`, including the reserved mechanical traversal
`population=training_audit_view, operation=page` (deterministic order, cursor
bound to build ID + training artifact + offset, page size 1–500) which
returns only sample IDs, contract-declared input fields and declared analysis
unit fields — never gold, public_output or source. Auditor-safe access is bound
to the deterministic delegation's stage/role/subject/packet identity rather
than inferred only from raw `State.current_stage`. The CLI mechanically narrows
semantic queries to the auditor-safe input scope and projects every returned
row to `{sample_id, unit_index, record, unit}` containing only contract-declared
fields; undeclared record or unit fields are refused outright.

## Finalize selection and promotion

The fixed reducer alone emits the registered Formal Audit. Finalization likewise
uses staging: `advance()` independently recomputes selection from the Artifact
Registry by rebuilding each scored version's Validation fan-out, replaying the
Validator Harness independently on every shard, verifying the sharded Execution
Receipt and deterministic merge, and then replaying the Evaluator Harness.

Only a current-iteration trailing unscored version proven by genuine shard-level
repeated no-progress, or a reproducibly failing Evaluation, may enter the prior-
best fallback path. The replayed result must match State best facts before all
four final outputs are promoted and registered as one admitted operation.

Directory-based version selection is retired; the selector accepts only a
workspace path.


## Audit metric semantics (Round 4.3.3)

Audit empirical_precision = Audit trace admission ratio. It is NOT prediction
precision and NOT Validation F1. The three numbers measure different objects
at different boundaries and must never be compared or averaged.
