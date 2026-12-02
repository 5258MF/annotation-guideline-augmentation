# Trusted Dataset Validator Plugin v1

Each dataset supplies one trusted `scripts/dataset_validator.py` Plugin. The Validator owns dataset-specific **mechanical legality** of Predictions; it does not score semantic correctness.

## Required API

The Plugin receives two regular-file `Path` values and returns only `counts` and `issues`. It does not receive reference annotations through the Harness.

The required module API is:

```python
VALIDATOR_API_VERSION = "creator-dataset-validator-v1"

def validate(input_path: Path, predictions_path: Path) -> dict:
    ...

def self_test() -> dict:
    ...
```

## Result contract

`validate()` returns exactly `counts` (`expected_records`, `parsed_records`, `valid_records`) and `issues`.

Counts are non-negative integers, `valid_records <= min(expected_records, parsed_records)`, and issue-free output must have all three counts equal.

Each issue has:

- `record_index` — 0-based or null;
- `path`;
- `code` matching `^[A-Za-z][A-Za-z0-9_]*$`;
- `severity` in `repairable/fatal`;
- non-empty `message`.

`(record_index, path, code)` must be unique.

## Fixed Harness behavior

The fixed `scripts/validate_output.py` Harness loads the sibling Plugin, validates its result, emits `creator-validator-report-v1`, and maps outcomes to:

- exit 0 — valid;
- exit 1 — repairable;
- exit 2 — fatal or Plugin contract error.

The Harness is a protocol component, not an OS-level filesystem sandbox.

The report has exactly `schema_version`, `valid`, `fatal`, `counts`, and
`issues`. Contract-level fatal failures use `counts: null` and a fatal
`plugin_contract_error` issue. Normal fatal dataset issues may retain integer
counts. The Harness does not deduplicate, invent, or rewrite valid Plugin
issues; it only applies deterministic ordering.

## Required property: subset compatibility

`validate()` **must be subset-compatible**.

Creator may pass any non-empty Gold-free input subset that preserves the dataset's declared input record shape, including an interior contiguous Validation shard that does not start at record zero.

`counts.expected_records` is the number of records in the **current** `input_path`, not the size of the complete Training or Validation partition.

The Plugin validates only the current `input_path + predictions_path` pair. It must not require a complete-partition row count, complete-partition digest or start-at-zero position.

This property is what allows each Annotation Runner shard to close its own Validator loop before deterministic fan-in.

## Creator verification

The Dataset Task Contract v1, not the Validator Plugin, describes the declarative public-output shape. Mechanical Setup checks the Contract and runs real Training/Validation `input + public_output` fixtures through the fixed Harness; no runtime Validator Spec or generated validation authority is created.

Mechanical Setup proves subset compatibility with a real deterministic interior slice from registered Validation using its corresponding `public_output`. A Plugin that accepts the complete Validation split but rejects that legal subset is not accepted as Creator infrastructure.

The Plugin's `--self-test` report is `creator-validator-self-test-v2`. It includes real synthetic cases covering `valid`, `malformed`, and `task_specific`, with at least one case for each outcome. Creator checks the report contract but does not infer the Plugin's internal control flow.

## Historical boundary

Historical generated Validators remain readable only. New Runs never generate or register a legacy `validator` Artifact, and a missing Plugin stops with `dataset_validator_missing`.
