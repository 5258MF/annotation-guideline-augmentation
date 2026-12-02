# Trusted Dataset Evaluator Plugin v1

Each dataset supplies one trusted, standard-library, single-file `dataset_evaluator.py` Plugin. The Evaluator owns dataset-specific **semantic scoring**.

Unified Prepared Validation is its only Gold file, and each row's `public_output` is the sole scoring projection. The Plugin receives that file plus one frozen Predictions file produced by Validator-passed shard fan-in and returns `creator-dataset-evaluator-result-v1`.

It must not score from `gold` or `analysis_units`.

## Required API

```python
EVALUATOR_API_VERSION = "creator-dataset-evaluator-v1"

def evaluate(gold_path: Path, predictions_path: Path) -> dict:
    ...

def self_test() -> dict:
    ...
```

## Scoring authority

The Plugin owns dataset-specific semantic units, exact matching, metrics, per-label accounting, error categories and deterministic differences.

It must distinguish:

- a complete semantic-empty prediction — valid and allowed to score `0.0`;
- an empty, malformed, missing or misaligned Predictions file — infrastructure failure with null primary value.

## Fixed Harness behavior

The fixed `evaluator_harness.py` owns Plugin loading, API/result validation, workflow counts, rounding finite floats to 12 places, report construction and exit codes.

- valid score, including `0.0` → exit 0;
- Plugin/contract/file/alignment failure → exit 2.

There is no exit 1 and no generated Evaluator fallback.

## Difference identity

Differences use stable record indices, non-empty outer Unified sample IDs, canonical categories, deterministic unit ordering and contiguous IDs.

The Error Analyst may explain these facts but cannot add, remove or reclassify them. The Stage Gate cross-checks every difference's record index and sample ID against the byte-identical normalized Unified Validation rows. Null sample IDs and fallback identity mapping are not supported.

## Runtime boundary

The Dataset Evaluator and fixed Harness are build-time infrastructure. They are not copied into the Annotation Skill and are not supplied to the Annotation Runner. This trusted-code protocol is not an OS-level sandbox.
