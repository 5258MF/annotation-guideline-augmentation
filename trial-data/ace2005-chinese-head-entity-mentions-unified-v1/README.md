# ACE 2005 Chinese Head Entity Mentions — Unified Prepared v1

Each JSONL row follows the six-field Unified Prepared Contract v1. `input` is
the Gold-free Validator/Runner input. `public_output` is the sole scoring Gold
projection. `gold` and `analysis_units` are equivalent positioned projections
with distinct semantic roles. Only non-whitespace rich sentences are retained;
sample IDs, document splits, and sentence numbering are unchanged.

Creator runs may register only `training.jsonl` and `validation.jsonl`.
`test.jsonl` remains user-side and must not enter Creator workflow state.
