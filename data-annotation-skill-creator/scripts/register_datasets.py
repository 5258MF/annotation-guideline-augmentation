"""Register user-prepared Training and Validation data without creating a split."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

try:
    from .annotation_common import dump_json, utc_now
except ImportError:
    from annotation_common import dump_json, utc_now


SCHEMA = "creator-dataset-registration-v2"
PARTITIONS = ("training", "validation")


def _resolve_input(path: Path, partition: str) -> dict[str, Any]:
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"{partition} path must not be a symlink")
    resolved = path.resolve(strict=True)
    if not (resolved.is_file() or resolved.is_dir()):
        raise ValueError(f"{partition} path must be a file or directory: {resolved}")
    return {
        "path": str(resolved),
        "kind": "file" if resolved.is_file() else "directory",
        "name": resolved.name,
    }


def register_datasets(
    training: Path,
    validation: Path,
    *,
    validator: Path | None = None,
    evaluator: Path | None = None,
    task_contract: Path | None = None,
) -> dict[str, Any]:
    registered = {
        "training": _resolve_input(training, "training"),
        "validation": _resolve_input(validation, "validation"),
    }
    if registered["training"]["path"].casefold() == registered["validation"]["path"].casefold():
        raise ValueError("training and validation must be different paths")
    result = {
        "schema_version": SCHEMA,
        "registered_at": utc_now(),
        "partitions": registered,
    }
    optional = {"dataset_validator": validator, "dataset_evaluator": evaluator, "dataset_task_contract": task_contract}
    supplied = {name: value for name, value in optional.items() if value is not None}
    if supplied:
        result["inputs"] = {name: _resolve_input(value, name) for name, value in supplied.items()}
    return result


def validate_registration(value: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(value, dict):
        return ["dataset registration must be an object"]
    if value.get("schema_version") != SCHEMA:
        errors.append(f"schema_version must be {SCHEMA}")
    partitions = value.get("partitions")
    if not isinstance(partitions, dict) or set(partitions) != set(PARTITIONS):
        errors.append("partitions must contain exactly training and validation")
        return errors
    resolved_values: list[str] = []
    for name in PARTITIONS:
        item = partitions.get(name)
        if not isinstance(item, dict):
            errors.append(f"partitions.{name} must be an object")
            continue
        path = item.get("path")
        if not isinstance(path, str) or not path.strip():
            errors.append(f"partitions.{name}.path must be non-empty")
            continue
        supplied = Path(path)
        if not supplied.is_absolute():
            errors.append(f"partitions.{name}.path must be absolute")
            continue
        if supplied.is_symlink():
            errors.append(f"partitions.{name}.path must not be a symlink")
            continue
        try:
            resolved = supplied.resolve(strict=True)
        except OSError as exc:
            errors.append(f"partitions.{name}.path is unavailable: {exc}")
            continue
        if not (resolved.is_file() or resolved.is_dir()):
            errors.append(f"partitions.{name}.path must be a file or directory")
        expected_kind = "file" if resolved.is_file() else "directory"
        if item.get("kind") != expected_kind:
            errors.append(f"partitions.{name}.kind is inconsistent")
        resolved_values.append(str(resolved).casefold())
    if len(resolved_values) == 2 and resolved_values[0] == resolved_values[1]:
        errors.append("training and validation paths must differ")
    inputs = value.get("inputs")
    if inputs is not None:
        if not isinstance(inputs, dict) or set(inputs) != {"dataset_validator", "dataset_evaluator", "dataset_task_contract"}:
            errors.append("inputs must contain dataset_validator, dataset_evaluator and dataset_task_contract")
        else:
            for name, item in inputs.items():
                if not isinstance(item, dict) or item.get("kind") != "file":
                    errors.append(f"inputs.{name} must be a regular file descriptor")
                    continue
                path = item.get("path")
                if not isinstance(path, str) or not path.strip():
                    errors.append(f"inputs.{name}.path must be non-empty")
                    continue
                supplied = Path(path)
                if not supplied.is_absolute():
                    errors.append(f"inputs.{name}.path must be absolute")
                    continue
                if supplied.is_symlink():
                    errors.append(f"inputs.{name}.path must not be a symlink")
                    continue
                try:
                    resolved = supplied.resolve(strict=True)
                except OSError as exc:
                    errors.append(f"inputs.{name}.path is unavailable: {exc}")
                    continue
                if not resolved.is_file() or resolved.is_symlink():
                    errors.append(f"inputs.{name}.path must be a regular file")
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description="Register pre-split Training and Validation data")
    parser.add_argument("--training", type=Path, required=True)
    parser.add_argument("--validation", type=Path, required=True)
    parser.add_argument("--validator", type=Path)
    parser.add_argument("--evaluator", type=Path)
    parser.add_argument("--task-contract", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if any(value is not None for value in (args.validator, args.evaluator, args.task_contract)) and not all(value is not None for value in (args.validator, args.evaluator, args.task_contract)):
            raise ValueError("validator, evaluator and task-contract must be supplied together")
        result = register_datasets(args.training, args.validation, validator=args.validator, evaluator=args.evaluator, task_contract=args.task_contract)
        dump_json(args.output, result)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"dataset registration failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
