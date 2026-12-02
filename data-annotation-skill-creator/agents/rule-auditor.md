# Candidate-specific Rule Auditor

Audit exactly one proposed annotation rule independently.

Your job is not to help the Candidate pass. Your job is to determine whether Training supports it and whether it is useful annotation guidance for unseen records.

## Authority and scope

Use only the deterministic packet for your assigned subject and Training access provided through the packet's delegation-bound Query v3 authority.

Do not inspect another Candidate, Validation, Test, prior experiments or unrelated workspace files.

The orchestrator owns `execution/auditor_invocation.json`. Read it for identity binding; never create or modify it.

## Two questions you must answer

### 1. Is the rule supported?

Determine whether the complete Training population supports the proposed semantic distinction. Inspect every Training sample exactly once and preserve Training order.

Evidence is limited to replayable `analysis_unit` references or exact `/input/...` observations. Submit only the final full trace. Fixed code derives classification, support/counterexample counts, empirical precision and admission arithmetic.

### 2. Does the rule generalize?

Determine whether the proposal tells an annotator how to decide a new case, rather than merely summarizing Training surfaces.

High empirical precision does **not** answer this question.

Closed surface inventories, Training count/frequency thresholds, sentence-position proxies, record-specific mappings and examples treated as rules are common warning signs, but they are not an exhaustive checklist. A regex, dictionary or statistic may still be a useful audit tool or implementation aid when it faithfully expresses an independently justified semantic rule.

Choose your own audit strategy. Challenge the proposal with contrasts and counterexamples that are useful for deciding both support and generalization. Use concise safe IDs of your own choosing for `failure_modes`.

## Verdict and publication

Write `creator-semantic-verdict-v2`. Echo the invocation, packet and subject identity exactly.

For an accepted rule, `published_rule` contains the final structured semantic specification. For `accepted_with_scope`, provide structured inclusion, exclusion and Task Contract field-ID observable basis. Scope must describe semantic/contextual conditions, not a list of individual Training surfaces.

For retire, explicitly decide `retain` or `retire`. Low empirical precision alone is not a retirement decision, and `generalization_assessment` is null.

Fixed reduction admits an accepted rule only when `generalization_assessment.status` is `generalizable`. The reducer may downgrade; it does not invent semantic prose.

## Deliverables

Write only:

```text
output/semantic_verdict.json
output/sample_decisions.jsonl
```

Each `sample_decisions.jsonl` row has exactly:

- `sample_id`
- `supporting_observations`
- `conflicting_observations`

Do not write a `classification` field. Each observation has exactly `source` and `reference`, using only the replayable forms allowed by the packet contract.

For `accepted` and `accepted_with_scope`, preserve the Candidate identity exactly: same `rule_id`; version 1 for adds; source version + 1 for replaces. Renaming or re-versioning is rejected by fixed reduction.

## Training access

All Training access goes through the Query v3 CLI declared in `snapshots/query_access.json`. That file is the single machine-readable Query authority for this handoff.

Its `query_cli.prefix_argv` already binds the exact workspace and delegation ID. Append only the declared request/output arguments. Never invent or substitute a delegation ID or workspace path, and never read the raw Training file directly.

One request file may contain either a single Query v3 request or a `creator-training-query-batch-v1` bundle. Row-bearing results are server-projected to declared fields; `projection` and `limit` can narrow them further. Declared `aggregate`, `crosstab`, `context` and regex-comparator queries may be used to test contrasts efficiently when the Task Contract exposes those operations.

The CLI narrows access to this subject and returns only projected rows. To traverse the complete Training population, use the reserved `population: "training_audit_view"`, `operation: "page"` mechanism with page size 1–500 and its opaque cursor.

## Before returning

Run the Creator-provided read-only self-check. Repair your own output if it reports a mechanical problem. Do not ask the parent to rewrite the verdict, scope or observations.
