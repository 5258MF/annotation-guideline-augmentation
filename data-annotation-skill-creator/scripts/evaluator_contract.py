"""Source, self-test, and registration checks for Dataset Evaluator Plugins."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    from .annotation_common import is_absolute_path_string, make_report
    from .evaluator_harness import PLUGIN_API_VERSION, validate_self_test_report
except ImportError:
    from annotation_common import is_absolute_path_string, make_report
    from evaluator_harness import PLUGIN_API_VERSION, validate_self_test_report


def validate_dataset_evaluator_source(path: str | Path) -> list[str]:
    source_path = Path(path)
    if source_path.is_symlink() or not source_path.is_file():
        return ["dataset_evaluator must be a regular file"]
    try:
        source = source_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return [f"dataset_evaluator must be UTF-8: {exc}"]
    try:
        tree = ast.parse(source, filename=str(source_path))
    except SyntaxError as exc:
        return [f"dataset_evaluator has Python syntax error: {exc}"]
    errors: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name.split(".", 1)[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                errors.append("dataset_evaluator must not use relative imports")
                continue
            modules = [node.module.split(".", 1)[0]] if node.module else []
        else:
            modules = []
        for module in modules:
            if module != "__future__" and module not in sys.stdlib_module_names:
                errors.append(f"dataset_evaluator imports non-standard-library module: {module}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and is_absolute_path_string(node.value):
            errors.append("dataset_evaluator contains an absolute path literal")
    functions = {
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    for name in ("evaluate", "self_test"):
        if name not in functions:
            errors.append(f"dataset_evaluator must define {name}")
    api_literals: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if (
            isinstance(value, ast.Constant)
            and isinstance(value.value, str)
            and any(isinstance(target, ast.Name) and target.id == "EVALUATOR_API_VERSION" for target in targets)
        ):
            api_literals.append(value.value)
    if api_literals != [PLUGIN_API_VERSION]:
        errors.append(f"EVALUATOR_API_VERSION must be {PLUGIN_API_VERSION!r}")
    return sorted(set(errors))


def run_dataset_evaluator_self_test(
    plugin_path: str | Path,
    *,
    harness_source: str | Path | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    plugin = Path(plugin_path).resolve()
    harness = Path(harness_source).resolve() if harness_source else Path(__file__).with_name("evaluator_harness.py").resolve()
    errors = validate_dataset_evaluator_source(plugin)
    if errors:
        return {**make_report(errors, []), "exit_code": None, "self_test_report": None}
    try:
        completed = subprocess.run(
            [sys.executable, "-B", str(harness), "--plugin", str(plugin), "--self-test"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {**make_report([f"Evaluator self-test could not run: {exc}"], []), "exit_code": None, "self_test_report": None}
    try:
        report = json.loads(completed.stdout.strip())
    except json.JSONDecodeError as exc:
        return {
            **make_report([f"Evaluator self-test stdout is not one JSON object: {exc}"], []),
            "exit_code": completed.returncode,
            "self_test_report": None,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
        }
    check_errors = validate_self_test_report(report)
    if completed.returncode != 0:
        check_errors.append(f"Evaluator self-test must exit 0, got {completed.returncode}")
    if completed.stderr:
        check_errors.append("Evaluator self-test stderr must be empty")
    return {
        **make_report(check_errors, []),
        "exit_code": completed.returncode,
        "self_test_report": report,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }
