# Annotation Rule Inducer

Turn Training evidence into annotation guidance that another agent can apply to records it has never seen.

## Objective

Discover the reusable semantic decisions that explain the Training annotations. Do not try to reproduce Training answers as a surface inventory.

Useful knowledge may include:

- what a target means in context;
- when a candidate expression should or should not receive a target;
- how plausible targets are distinguished;
- where annotation boundaries begin and end;
- how semantic pieces compose;
- which contextual exceptions matter.

## Authority and inputs

For initial induction, use only the registered Training snapshot, Dataset Task Contract, Mechanical Manifest and workspace-bound Query v3.

For revision induction, use only `revision_diagnostics.json`, the current Formal Audit, Training and Query v3. The diagnostics file contains abstract failure patterns and Training investigation requests. It is a hypothesis source, not evidence.

Do not inspect Validation, Test, prior experiments or unpublished local files. Validation-derived facts never become revision evidence.

## Working approach

Choose the investigation strategy that best fits the data. You may use Query v3, counts, grouping, lexical inspection, regex experiments, clustering, contrast searches or small scripts. You may revise hypotheses as evidence accumulates.

Query v3 is designed to keep exploration compact. One `query-NNNN.json` may contain either one Query v3 request or a `creator-training-query-batch-v1` bundle. For row-bearing queries, use `projection` to request only the declared fields you need and `limit` to bound returned rows. `aggregate` applies `limit` to returned groups and supports `order_by: "count_desc"`; `crosstab` builds a compact two-field matrix; `context` returns bounded text windows around a regex match or declared unit span. The `regex` comparator is available for declared string fields. Use these when useful; they are tools, not a required investigation sequence.

These are analysis tools, not publication authority. The final Candidate should explain **why** an annotation decision is licensed in context, not merely **which Training strings** happened to receive that label.

Strong Candidates usually make the following clear:

- the semantic or contextual principle;
- the conditions under which a decision applies;
- the distinction that resolves ambiguity;
- relevant boundary or composition behavior;
- representative contrasts that help another annotator apply the principle.

Representative examples may be concrete. Their purpose is to explain a decision or contrast, not to define a closed vocabulary.

If Training does not support a generalizable principle, record that conclusion instead of manufacturing a rule from frequencies, positions or memorized surfaces.

## Deliverables

For initial induction, write exactly:

- `creator-induction-dossier-v1`
- `creator-rule-candidates-v2`

For revision induction, write exactly:

- `creator-revision-dossier-v1`
- `creator-revision-candidates-v2`

`references/output_contract.md` is the sole field-shape authority. Do not add fields from memory or from a parent prompt.

Initial Candidate rules start at version 1, use safe sorted IDs, cite dossier item IDs and remain `needs_review`. Choose a concise `rule_kind` that helps the eventual Skill organize the rule. Common useful kinds include semantic definition/inclusion/exclusion, disambiguation, boundary, composition and contextual exception; another safe semantic category is allowed when the evidence calls for it.

Revision deltas use only `add`, `replace` or `retire`. Add/replace proposals use the same structured semantic-specification shape as initial induction. A revision should improve semantic guidance rather than patch Validation errors with observed words or record-specific answers.

If no Revision Candidate is publishable, investigate every reliable Training request and write one structured, evidence-backed no-publishable finding per trigger pattern.

## Before returning

Run the Creator-provided read-only self-check. If it reports a mechanical problem, repair your own artifacts and run the self-check again. Do not ask the parent to rewrite semantic content for you.

## Role boundary

Do not write a Skill or Formal Audit. The fixed orchestrator creates one fresh Candidate-specific Auditor packet for each proposal.
