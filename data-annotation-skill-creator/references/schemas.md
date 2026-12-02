# Active schemas

Use this file as a schema-name lookup. Exact field shapes remain owned by the corresponding fixed implementation and generated `references/output_contract.md` handoffs; do not reconstruct schemas from memory.

## State, inputs and mechanical setup

```text
creator-build-state-v4
creator-artifact-registry-v3
creator-dataset-task-contract-v1
creator-unified-prepared-v1-jsonl
creator-training-query-v3
creator-training-query-result-v3
creator-training-query-batch-v1
creator-training-query-batch-result-v1
creator-mechanical-manifest-v1
```

## Semantic induction and handoff

```text
creator-induction-dossier-v1
creator-rule-candidates-v2
creator-stage-handoff-v8
```

## Audit

```text
creator-semantic-verdict-v2
creator-auditor-invocation-v1
creator-audit-packet-v1
creator-audit-fanout-manifest-v1
creator-audit-query-access-v3
creator-formal-rule-audit-v2
```

## Revision

```text
creator-revision-dossier-v1
creator-revision-audit-dossier-slice-v2
creator-revision-candidates-v2
creator-formal-revision-audit-v2
```

## Validation, evaluation and diagnostics

```text
creator-execution-receipt-v1
creator-execution-receipt-v2
creator-validation-fanout-manifest-v1
creator-validation-shard-handoff-v1
creator-validator-report-v1
creator-evaluation-v1
creator-semantic-error-report-v1
```

Historical schemas remain only in historical records and are not accepted by new Runs.

Representative examples, when present in an admitted structured semantic rule, are compiled inside semantic rule references. The runtime Skill has no separate examples directory.

Formal Audit object-key serialization order is not semantic, but reducer-owned
array order is exact. Deterministic audit and finalization artifacts contain no
timestamps, UUIDs or generated-at fields; invocation UUIDs live only in the
runtime receipt and its echoed Auditor outputs.
