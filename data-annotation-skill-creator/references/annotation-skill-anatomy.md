# Published Skill anatomy

Skill Assembly compiles the current Formal Audit into a runtime annotation guide.

## Runtime tree

The published Skill contains only what an Annotation Runner needs:

- concise `SKILL.md`;
- `references/annotation_rules.md` as the rule index;
- semantic rule documents generated from accepted Formal Audit rules;
- `references/output_format.md`;
- fixed Validator Harness;
- registered Dataset Validator Plugin.

Depending on the accepted `rule_kind` values, semantic references may include target-specific files and documents for boundaries, disambiguation, composition, contextual exceptions or cross-target rules.

## Semantic content

Only `accepted` / `accepted_with_scope` rules with `generalization_assessment.status = generalizable` are compiled.

Each published rule preserves the audited structured semantic specification: principle, decision conditions, applicable targets, boundary guidance when present, and representative contrasts when present. Representative examples explain how the principle applies; they do not define a closed vocabulary.

For `accepted_with_scope`, the final audited inclusion/exclusion guidance is added to the published rule.

Rejected and needs-review rules publish no semantic guidance.

## Excluded build-time material

The runtime Skill contains no Evaluator, Gold, Training, Validation, State, reports, audit evidence, support/counterexample sample IDs or local workspace paths.

The exact tree is rebuilt in a temporary directory and byte-compared before admission.
