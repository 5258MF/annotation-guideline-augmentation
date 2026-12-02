"""Validate the sole structured runtime scope used by audited rules."""
from __future__ import annotations

from typing import Any


def extract_audited_scope(rule: dict[str, Any], task_contract: dict[str, Any]) -> dict[str, Any]:
    rule_id = str(rule.get("rule_id") or "<unknown>")
    scope = rule.get("scope")
    if not isinstance(scope, dict) or set(scope) != {"inclusion", "exclusion", "observable_basis"}:
        raise ValueError(f"{rule_id} scope must contain inclusion, exclusion and observable_basis")
    result: dict[str, Any] = {}
    for field in ("inclusion", "exclusion"):
        values = scope[field]
        if not isinstance(values, list) or (field == "inclusion" and not values):
            raise ValueError(f"{rule_id} scope.{field} must be a {'non-empty ' if field == 'inclusion' else ''}array")
        if any(not isinstance(item, str) or not item.strip() for item in values) or len(values) != len(set(values)):
            raise ValueError(f"{rule_id} scope.{field} must contain unique non-empty strings")
        result[field] = list(values)
    basis = scope["observable_basis"]
    if not isinstance(basis, list) or not basis:
        raise ValueError(f"{rule_id} scope.observable_basis must be non-empty")
    fields = task_contract.get("record_fields", {}) if isinstance(task_contract, dict) else {}
    normalized: list[dict[str, str]] = []
    for index, item in enumerate(basis):
        if not isinstance(item, dict) or set(item) != {"field"} or not isinstance(item.get("field"), str):
            raise ValueError(f"{rule_id} scope.observable_basis[{index}] must contain only field")
        field_id = item["field"]
        if not field_id.startswith("record."):
            raise ValueError(f"{rule_id} scope basis must reference record fields")
        declaration = fields.get(field_id.removeprefix("record."))
        if not isinstance(declaration, dict) or not str(declaration.get("pointer", "")).startswith("/input/"):
            raise ValueError(f"{rule_id} scope basis {field_id} is not Runner-visible input")
        normalized.append({"field": field_id})
    if len({item["field"] for item in normalized}) != len(normalized):
        raise ValueError(f"{rule_id} scope.observable_basis contains duplicates")
    result["observable_basis"] = normalized
    return result
