"""Dataset-neutral Training query protocol v3.

The query layer is mechanical only. It exposes fields declared by the
Dataset Task Contract and never assigns semantic meanings to matches.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.annotation_common import dump_json, make_report
from scripts.task_contract import TaskContractError, resolve_pointer, validate_task_contract


SCHEMA = "creator-training-query-v3"
RESULT_SCHEMA = "creator-training-query-result-v3"
ANALYSIS_RESULT_SCHEMA = "creator-training-analysis-result-v3"
BATCH_SCHEMA = "creator-training-query-batch-v1"
BATCH_RESULT_SCHEMA = "creator-training-query-batch-result-v1"
OPERATIONS = {"filter", "count", "aggregate", "representative_examples", "crosstab", "context"}
COMPARATORS = {"eq", "ne", "in", "contains", "exists", "gt", "gte", "lt", "lte", "regex"}
POPULATIONS = {"records", "analysis_units"}
BATCH_MAX_REQUESTS = 128
CONTEXT_MAX_WINDOW = 200
SAFE_QUERY_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
PAGE_OPERATION = "page"
PAGE_POPULATION = "training_audit_view"
PAGE_SCHEMA = "creator-training-audit-page-v1"
PAGE_MAX_SIZE = 500
PAGE_RESERVED_KEYS = {"conditions", "scope_conditions", "unit_condition", "group_by", "projection", "limit"}


def _field_scope(field: Any) -> str | None:
    if not isinstance(field, str):
        return None
    if field.startswith("record."):
        return "record"
    if field.startswith("unit."):
        return "unit"
    return None


def _declared_field_type(capabilities: Any, field: Any) -> str | None:
    if not isinstance(capabilities, dict) or not isinstance(field, str):
        return None
    contract = capabilities.get("task_contract")
    if not isinstance(contract, dict):
        return None
    scope = _field_scope(field)
    name = field.split(".", 1)[1] if "." in field else ""
    if scope == "record":
        if name == "sample_id":
            return "string"
        declaration = contract.get("record_fields", {}).get(name)
    elif scope == "unit":
        declaration = contract.get("analysis_units", {}).get("fields", {}).get(name)
    else:
        return None
    return declaration.get("type") if isinstance(declaration, dict) else None


def _resolve_declared(record: dict[str, Any], field: str, contract: dict[str, Any], *, unit: dict[str, Any] | None = None) -> tuple[bool, Any]:
    scope = _field_scope(field)
    if scope == "record":
        name = field.removeprefix("record.")
        if name == "sample_id":
            # Reserved mechanical identity field: resolves the Unified record["sample_id"]
            # without entering Task Contract record_fields or duplicating into result rows.
            if "sample_id" not in record:
                return False, None
            return True, record["sample_id"]
        declaration = contract.get("record_fields", {}).get(name)
        if not isinstance(declaration, dict):
            return False, None
        try:
            return True, resolve_pointer(record, declaration["pointer"])
        except (KeyError, IndexError, TaskContractError):
            return False, None
    if scope == "unit" and unit is not None:
        name = field.removeprefix("unit.")
        declaration = contract.get("analysis_units", {}).get("fields", {}).get(name)
        if not isinstance(declaration, dict):
            return False, None
        try:
            return True, resolve_pointer(unit, declaration["pointer"])
        except (KeyError, IndexError, TaskContractError):
            return False, None
    return False, None


def _compare(exists: bool, actual: Any, condition: dict[str, Any]) -> bool:
    operation = condition.get("op", "eq")
    expected = condition.get("value")
    if operation == "exists":
        return exists == bool(expected if expected is not None else True)
    if operation == "eq":
        return exists and actual == expected
    if operation == "ne":
        return not exists or actual != expected
    if operation == "in":
        return exists and isinstance(expected, list) and actual in expected
    if operation == "contains":
        try:
            return exists and expected in actual
        except TypeError:
            return False
    if operation == "regex":
        if not exists or not isinstance(actual, str) or not isinstance(expected, str):
            return False
        try:
            return re.search(expected, actual) is not None
        except re.error:
            return False
    if operation in {"gt", "gte", "lt", "lte"}:
        if not exists:
            return False
        try:
            return {
                "gt": actual > expected,
                "gte": actual >= expected,
                "lt": actual < expected,
                "lte": actual <= expected,
            }[operation]
        except TypeError:
            return False
    return False


def _validate_conditions(conditions: Any, *, prefix: str, declared_fields: set[str], allowed_scopes: set[str]) -> list[str]:
    errors: list[str] = []
    if not isinstance(conditions, list):
        return [f"{prefix} must be an array"]
    for index, condition in enumerate(conditions):
        location = f"{prefix}[{index}]"
        if not isinstance(condition, dict):
            errors.append(f"{location} must be an object")
            continue
        field = condition.get("field")
        scope = _field_scope(field)
        if field not in declared_fields:
            errors.append(f"{location}.field is not declared")
        if scope not in allowed_scopes:
            errors.append(f"{location}.field is not allowed for this population")
        operation = condition.get("op", "eq")
        if operation not in COMPARATORS:
            errors.append(f"{location}.op must be one of {sorted(COMPARATORS)}")
        if operation != "exists" and "value" not in condition:
            errors.append(f"{location}.value is required")
        if operation == "exists" and "value" in condition and not isinstance(condition["value"], bool):
            errors.append(f"{location}.value must be boolean for exists")
        if operation == "in" and "value" in condition and not isinstance(condition["value"], list):
            errors.append(f"{location}.value must be an array for in")
        if operation == "regex" and "value" in condition:
            if not isinstance(condition["value"], str):
                errors.append(f"{location}.value must be a regex string")
            else:
                try:
                    re.compile(condition["value"])
                except re.error as exc:
                    errors.append(f"{location}.value is not a valid regex: {exc}")
    return errors


def validate_capabilities(value: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(value, dict):
        return make_report(["query capabilities must be an object"], [])
    fields = value.get("fields")
    operations = value.get("operations")
    if not isinstance(fields, list) or not fields or len(fields) != len(set(fields)) or not all(isinstance(item, str) and _field_scope(item) for item in fields):
        errors.append("query capabilities.fields must be unique record.* or unit.* references")
    if not isinstance(operations, list) or not operations or len(operations) != len(set(operations)) or any(item not in OPERATIONS for item in operations):
        errors.append(f"query capabilities.operations must use only {sorted(OPERATIONS)}")
    return make_report(errors, [])


def validate_request(request: Any, capabilities: Any) -> dict[str, Any]:
    errors: list[str] = []
    capability_report = validate_capabilities(capabilities)
    errors.extend(capability_report["errors"])
    if not isinstance(request, dict):
        return make_report(errors + ["query request must be an object"], [])
    if request.get("schema_version") not in {None, SCHEMA}:
        errors.append(f"schema_version must be {SCHEMA}")
    population = request.get("population")
    if population not in POPULATIONS:
        errors.append(f"population must be one of {sorted(POPULATIONS)}")
    operation = request.get("operation")
    if operation not in OPERATIONS:
        errors.append(f"operation must be one of {sorted(OPERATIONS)}")
    declared = set(capabilities.get("fields", [])) if isinstance(capabilities, dict) else set()
    if isinstance(capabilities, dict) and operation not in set(capabilities.get("operations", [])):
        errors.append(f"operation {operation!r} is not declared")
    allowed = {"record"} if population == "records" else {"record", "unit"}
    errors.extend(_validate_conditions(request.get("conditions", []), prefix="conditions", declared_fields=declared, allowed_scopes=allowed))
    if "scope_conditions" in request:
        errors.extend(_validate_conditions(request.get("scope_conditions"), prefix="scope_conditions", declared_fields=declared, allowed_scopes=allowed))
    for field_name in ("group_by", "projection"):
        values = request.get(field_name, [])
        if not isinstance(values, list) or len(values) != len(set(values)) or any(item not in declared or _field_scope(item) not in allowed for item in values):
            errors.append(f"{field_name} contains undeclared or disallowed fields")
    group_by = request.get("group_by", [])
    if operation == "crosstab" and (not isinstance(group_by, list) or len(group_by) != 2):
        errors.append("crosstab requires group_by with exactly two declared fields")
    order_by = request.get("order_by", "key")
    if operation == "aggregate":
        if order_by not in {"key", "count_desc"}:
            errors.append("aggregate.order_by must be key or count_desc")
    elif "order_by" in request:
        errors.append("order_by is only valid for aggregate")
    if population == "records" and "unit_condition" in request:
        unit_condition = request.get("unit_condition")
        if not isinstance(unit_condition, dict) or unit_condition.get("quantifier") not in {"any", "none"}:
            errors.append("records.unit_condition.quantifier must be any or none")
        else:
            errors.extend(_validate_conditions(unit_condition.get("conditions", []), prefix="unit_condition.conditions", declared_fields=declared, allowed_scopes={"unit"}))
    elif population == "analysis_units" and "unit_condition" in request:
        errors.append("unit_condition is only valid for records population")
    limit = request.get("limit", 10)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 0 < limit <= 1000:
        errors.append("limit must be an integer from 1 through 1000")
    if operation == "context":
        text_field = request.get("text_field")
        if text_field not in declared or _field_scope(text_field) != "record":
            errors.append("context.text_field must be a declared record field")
        elif _declared_field_type(capabilities, text_field) != "string":
            errors.append("context.text_field must declare string type")
        pattern_present = "pattern" in request
        anchor_present = "anchor" in request
        if pattern_present == anchor_present:
            errors.append("context requires exactly one of pattern or anchor")
        if pattern_present:
            pattern = request.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                errors.append("context.pattern must be a non-empty regex string")
            else:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    errors.append(f"context.pattern is not a valid regex: {exc}")
        if anchor_present:
            anchor = request.get("anchor")
            if population != "analysis_units":
                errors.append("context.anchor requires analysis_units population")
            if not isinstance(anchor, dict) or set(anchor) != {"start_field", "end_field"}:
                errors.append("context.anchor must contain exactly start_field and end_field")
            else:
                for name in ("start_field", "end_field"):
                    field = anchor.get(name)
                    if field not in declared or _field_scope(field) != "unit":
                        errors.append(f"context.anchor.{name} must be a declared unit field")
                    elif _declared_field_type(capabilities, field) != "integer":
                        errors.append(f"context.anchor.{name} must declare integer type")
        window = request.get("context_window", 16)
        if not isinstance(window, int) or isinstance(window, bool) or not 0 <= window <= CONTEXT_MAX_WINDOW:
            errors.append(f"context_window must be an integer from 0 through {CONTEXT_MAX_WINDOW}")
    return make_report(errors, [])


def _record_matches(record: dict[str, Any], conditions: list[dict[str, Any]], contract: dict[str, Any], unit: dict[str, Any] | None) -> bool:
    return all(_compare(*_resolve_declared(record, condition["field"], contract, unit=unit), condition) for condition in conditions)


def _rows(records: list[dict[str, Any]], request: dict[str, Any], contract: dict[str, Any], *, include_conditions: bool = True) -> list[dict[str, Any]]:
    population = request["population"]
    scope_conditions = request.get("scope_conditions", [])
    conditions = request.get("conditions", []) if include_conditions else []
    rows: list[dict[str, Any]] = []
    for record in records:
        units = record.get("analysis_units", [])
        if population == "records":
            if not _record_matches(record, scope_conditions, contract, None):
                continue
            unit_condition = request.get("unit_condition")
            if unit_condition:
                matching_units = [unit for unit in units if _record_matches(record, unit_condition.get("conditions", []), contract, unit)]
                if (unit_condition["quantifier"] == "any") != bool(matching_units):
                    continue
            if _record_matches(record, conditions, contract, None):
                rows.append({"record": record, "unit": None, "unit_index": None})
        else:
            for unit_index, unit in enumerate(units):
                if _record_matches(record, scope_conditions, contract, unit) and _record_matches(record, conditions, contract, unit):
                    rows.append({"record": record, "unit": unit, "unit_index": unit_index})
    return rows


def _ref(row: dict[str, Any]) -> dict[str, Any]:
    return {"sample_id": row["record"]["sample_id"], "unit_index": row["unit_index"]}


def _projection_fields(request: dict[str, Any], capabilities: dict[str, Any]) -> list[str]:
    requested = request.get("projection")
    if isinstance(requested, list):
        return list(requested)
    allowed_scopes = {"record"} if request.get("population") == "records" else {"record", "unit"}
    return [
        field for field in capabilities.get("fields", [])
        if field != "record.sample_id" and _field_scope(field) in allowed_scopes
    ]


def _project_row(row: dict[str, Any], fields: list[str], contract: dict[str, Any]) -> dict[str, Any]:
    projected_record: dict[str, Any] = {}
    projected_unit: dict[str, Any] | None = {} if row.get("unit") is not None else None
    for field in fields:
        if field == "record.sample_id":
            continue
        exists, value = _resolve_declared(row["record"], field, contract, unit=row.get("unit"))
        if not exists:
            continue
        scope = _field_scope(field)
        name = field.split(".", 1)[1]
        if scope == "record":
            projected_record[name] = value
        elif scope == "unit" and projected_unit is not None:
            projected_unit[name] = value
    return {
        "sample_id": row["record"]["sample_id"],
        "unit_index": row["unit_index"],
        "record": projected_record,
        "unit": projected_unit,
    }


def _aggregate_rows(matches: list[dict[str, Any]], request: dict[str, Any], contract: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    groups: dict[str, int] = {}
    for row in matches:
        values = []
        for field in request.get("group_by", []):
            exists, value = _resolve_declared(row["record"], field, contract, unit=row["unit"])
            values.append(value if exists else None)
        key = json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        groups[key] = groups.get(key, 0) + 1
    items = [{"key": key, "count": groups[key]} for key in groups]
    if request.get("order_by", "key") == "count_desc":
        items.sort(key=lambda item: (-item["count"], item["key"]))
    else:
        items.sort(key=lambda item: item["key"])
    total = len(items)
    return items[: request.get("limit", 10)], total


def _crosstab_rows(matches: list[dict[str, Any]], request: dict[str, Any], contract: dict[str, Any]) -> tuple[list[dict[str, Any]], int, int]:
    row_field, column_field = request["group_by"]
    matrix: dict[str, dict[str, Any]] = {}
    all_columns: set[str] = set()
    for row in matches:
        row_exists, row_value = _resolve_declared(row["record"], row_field, contract, unit=row["unit"])
        col_exists, col_value = _resolve_declared(row["record"], column_field, contract, unit=row["unit"])
        row_value = row_value if row_exists else None
        col_value = col_value if col_exists else None
        row_key = json.dumps(row_value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        col_key = json.dumps(col_value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        all_columns.add(col_key)
        bucket = matrix.setdefault(row_key, {"row": row_value, "columns": {}, "total": 0})
        bucket["columns"].setdefault(col_key, {"column": col_value, "count": 0})
        bucket["columns"][col_key]["count"] += 1
        bucket["total"] += 1
    table = [
        {
            "row": bucket["row"],
            "total": bucket["total"],
            "columns": [bucket["columns"][key] for key in sorted(bucket["columns"])],
        }
        for bucket in matrix.values()
    ]
    table.sort(key=lambda item: (-item["total"], json.dumps(item["row"], ensure_ascii=False, separators=(",", ":"), sort_keys=True)))
    total_rows = len(table)
    return table[: request.get("limit", 10)], total_rows, len(all_columns)


def _context_rows(matches: list[dict[str, Any]], request: dict[str, Any], capabilities: dict[str, Any], contract: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    fields = _projection_fields(request, capabilities)
    text_field = request["text_field"]
    window = request.get("context_window", 16)
    contexts: list[dict[str, Any]] = []
    pattern = request.get("pattern")
    anchor = request.get("anchor")
    limit = request.get("limit", 10)
    total = 0
    for row in matches:
        exists, text = _resolve_declared(row["record"], text_field, contract, unit=row.get("unit"))
        if not exists or not isinstance(text, str):
            raise ValueError("context.text_field must resolve to string values")
        spans: list[tuple[int, int]] = []
        if isinstance(pattern, str):
            spans = [(match.start(), match.end()) for match in re.finditer(pattern, text)]
        elif isinstance(anchor, dict):
            start_exists, start = _resolve_declared(row["record"], anchor["start_field"], contract, unit=row.get("unit"))
            end_exists, end = _resolve_declared(row["record"], anchor["end_field"], contract, unit=row.get("unit"))
            if not start_exists or not end_exists or not isinstance(start, int) or isinstance(start, bool) or not isinstance(end, int) or isinstance(end, bool):
                raise ValueError("context anchor fields must resolve to integer spans")
            if not 0 <= start <= end <= len(text):
                raise ValueError("context anchor span is outside text_field bounds")
            spans = [(start, end)]
        for start, end in spans:
            total += 1
            if len(contexts) >= limit:
                continue
            item = _project_row(row, fields, contract)
            item.update({
                "start": start,
                "end": end,
                "match": text[start:end],
                "before": text[max(0, start - window):start],
                "after": text[end:end + window],
            })
            contexts.append(item)
    return contexts, total


def execute_query(records: Iterable[dict[str, Any]], request: dict[str, Any], capabilities: dict[str, Any], contract: dict[str, Any] | None = None) -> dict[str, Any]:
    validation = validate_request(request, capabilities)
    if not validation["valid"]:
        raise ValueError("invalid Training query: " + "; ".join(validation["errors"]))
    if contract is None:
        contract = capabilities.get("task_contract") if isinstance(capabilities, dict) else None
    if not isinstance(contract, dict):
        raise ValueError("Query v3 requires the validated Task Contract")
    contract_report = validate_task_contract(contract)
    if not contract_report["valid"]:
        raise ValueError("invalid Task Contract: " + "; ".join(contract_report["errors"]))
    rows = [record for record in records if isinstance(record, dict)]
    matches = _rows(rows, request, contract)
    scoped_request = dict(request)
    scoped_request["conditions"] = []
    # Keep the explicit record-level unit quantifier in the denominator.  The
    # main conditions select matches; ``unit_condition`` selects the record
    # population and must therefore also apply to nonmatches.
    scoped = _rows(rows, scoped_request, contract, include_conditions=False)
    match_keys = {(row["record"]["sample_id"], row["unit_index"]) for row in matches}
    nonmatches = [row for row in scoped if (row["record"]["sample_id"], row["unit_index"]) not in match_keys]
    limit = request.get("limit", 10)
    result: dict[str, Any] = {
        "schema_version": RESULT_SCHEMA,
        "population": request["population"],
        "operation": request["operation"],
        "source_population": len(rows) if request["population"] == "records" else sum(len(record.get("analysis_units", [])) for record in rows),
        "analysis_population": len(scoped),
        "match_count": len(matches),
        "nonmatch_count": len(nonmatches),
        "match_refs": [_ref(row) for row in matches[:limit]],
        "nonmatch_refs": [_ref(row) for row in nonmatches[:limit]],
        "sample_references": [_ref(row) for row in matches[:limit]] + [_ref(row) for row in nonmatches[:limit]],
    }
    if request["operation"] in {"filter", "representative_examples"}:
        fields = _projection_fields(request, capabilities)
        result["projection"] = fields
        result["rows"] = [_project_row(row, fields, contract) for row in matches[:limit]]
        result["returned_count"] = len(result["rows"])
        result["truncated"] = len(matches) > len(result["rows"])
    elif request["operation"] == "count":
        result["count"] = len(matches)
    elif request["operation"] == "aggregate":
        groups, group_count = _aggregate_rows(matches, request, contract)
        result["groups"] = groups
        result["group_count"] = group_count
        result["returned_count"] = len(groups)
        result["truncated"] = group_count > len(groups)
    elif request["operation"] == "crosstab":
        table, row_count, column_count = _crosstab_rows(matches, request, contract)
        result["table"] = table
        result["row_count"] = row_count
        result["column_count"] = column_count
        result["returned_count"] = len(table)
        result["truncated"] = row_count > len(table)
    elif request["operation"] == "context":
        contexts, context_count = _context_rows(matches, request, capabilities, contract)
        result["projection"] = _projection_fields(request, capabilities)
        result["contexts"] = contexts
        result["context_count"] = context_count
        result["returned_count"] = len(contexts)
        result["truncated"] = context_count > len(contexts)
    return result


def validate_batch_request(value: Any, capabilities: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(value, dict) or set(value) != {"schema_version", "requests"}:
        return make_report([f"batch request must be an exact {BATCH_SCHEMA} object"], [])
    if value.get("schema_version") != BATCH_SCHEMA:
        errors.append(f"batch schema_version must be {BATCH_SCHEMA}")
    requests = value.get("requests")
    if not isinstance(requests, list) or not requests or len(requests) > BATCH_MAX_REQUESTS:
        errors.append(f"batch requests must contain 1 through {BATCH_MAX_REQUESTS} items")
        requests = []
    seen: set[str] = set()
    for index, item in enumerate(requests):
        prefix = f"requests[{index}]"
        if not isinstance(item, dict) or set(item) != {"query_id", "request"}:
            errors.append(f"{prefix} must contain exactly query_id and request")
            continue
        query_id = item.get("query_id")
        if not isinstance(query_id, str) or not SAFE_QUERY_ID.fullmatch(query_id):
            errors.append(f"{prefix}.query_id must be a safe ID")
        elif query_id in seen:
            errors.append(f"{prefix}.query_id must be unique")
        else:
            seen.add(query_id)
        request = item.get("request")
        if isinstance(request, dict) and request.get("operation") == PAGE_OPERATION:
            errors.append(f"{prefix}.request cannot use auditor page operation inside a batch")
            continue
        report = validate_request(request, capabilities)
        errors.extend(f"{prefix}.request: {message}" for message in report["errors"])
    return make_report(errors, [], [f"request_count={len(requests)}"])


def execute_batch(records: Iterable[dict[str, Any]], batch: dict[str, Any], capabilities: dict[str, Any], contract: dict[str, Any] | None = None) -> dict[str, Any]:
    report = validate_batch_request(batch, capabilities)
    if not report["valid"]:
        raise ValueError("invalid Training query batch: " + "; ".join(report["errors"]))
    if contract is None:
        contract = capabilities.get("task_contract") if isinstance(capabilities, dict) else None
    if not isinstance(contract, dict):
        raise ValueError("Query v3 batch requires the validated Task Contract")
    materialized = [record for record in records if isinstance(record, dict)]
    results = [
        {"query_id": item["query_id"], "result": execute_query(materialized, item["request"], capabilities, contract)}
        for item in batch["requests"]
    ]
    return {"schema_version": BATCH_RESULT_SCHEMA, "request_count": len(results), "results": results}


def _page_binding(build_id: str, training_artifact_id: str, offset: int) -> str:
    payload = json.dumps({"build_id": build_id, "training_artifact_id": training_artifact_id, "offset": offset}, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return payload


def _decode_cursor(cursor: Any, build_id: str, training_artifact_id: str) -> int:
    if not isinstance(cursor, str):
        raise ValueError("cursor must be null or a deterministic cursor string")
    try:
        decoded = json.loads(cursor)
    except json.JSONDecodeError as exc:
        raise ValueError(f"cursor is malformed: {exc}") from exc
    if not isinstance(decoded, dict) or set(decoded) != {"build_id", "training_artifact_id", "offset"}:
        raise ValueError("cursor must bind build_id, training_artifact_id and offset")
    if decoded["build_id"] != build_id or decoded["training_artifact_id"] != training_artifact_id:
        raise ValueError("cursor does not belong to this Build identity")
    offset = decoded["offset"]
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("cursor offset must be a non-negative integer")
    return offset


def validate_page_request(request: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(request, dict):
        return make_report(["query request must be an object"], [])
    if request.get("schema_version") not in {None, SCHEMA}:
        errors.append(f"schema_version must be {SCHEMA}")
    if request.get("population") != PAGE_POPULATION:
        errors.append(f"population must be {PAGE_POPULATION}")
    if request.get("operation") != PAGE_OPERATION:
        errors.append(f"operation must be {PAGE_OPERATION}")
    for key in PAGE_RESERVED_KEYS:
        if key in request:
            errors.append(f"{key} is not valid for {PAGE_OPERATION} requests")
    params = request.get("params")
    if not isinstance(params, dict):
        errors.append("params must be an object")
    else:
        if set(params) - {"page_size", "cursor"}:
            errors.append("params supports only page_size and cursor")
        size = params.get("page_size")
        if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= PAGE_MAX_SIZE:
            errors.append(f"params.page_size must be an integer from 1 through {PAGE_MAX_SIZE}")
        if "cursor" in params and params["cursor"] is not None and not isinstance(params["cursor"], str):
            errors.append("params.cursor must be null or a string")
    return make_report(errors, [])


def execute_training_page(records: list[dict[str, Any]], request: dict[str, Any], contract: dict[str, Any], *, build_id: str, training_artifact_id: str) -> dict[str, Any]:
    validation = validate_page_request(request)
    if not validation["valid"]:
        raise ValueError("invalid Training audit page request: " + "; ".join(validation["errors"]))
    contract_report = validate_task_contract(contract)
    if not contract_report["valid"]:
        raise ValueError("invalid Task Contract: " + "; ".join(contract_report["errors"]))
    params = request.get("params") or {}
    size = params["page_size"]
    cursor = params.get("cursor")
    offset = 0 if cursor is None else _decode_cursor(cursor, build_id, training_artifact_id)
    record_fields = contract.get("record_fields", {})
    unit_fields = contract.get("analysis_units", {}).get("fields", {})
    rows: list[dict[str, Any]] = []
    for record in records[offset:offset + size]:
        if not isinstance(record, dict):
            raise ValueError("normalized_training contains non-object rows")
        projected_input: dict[str, Any] = {}
        for name, declaration in sorted(record_fields.items()):
            pointer = declaration.get("pointer")
            if not (isinstance(pointer, str) and (pointer == "/input" or pointer.startswith("/input/"))):
                continue
            try:
                exists, value = True, resolve_pointer(record, declaration["pointer"])
            except (KeyError, IndexError, TaskContractError):
                continue
            if exists:
                projected_input[name] = value
        units: list[dict[str, Any]] = []
        for unit_index, unit in enumerate(record.get("analysis_units", [])):
            projected_unit: dict[str, Any] = {"unit_index": unit_index}
            for name, declaration in sorted(unit_fields.items()):
                try:
                    exists, value = True, resolve_pointer(unit, declaration["pointer"])
                except (KeyError, IndexError, TaskContractError):
                    continue
                if exists:
                    projected_unit[name] = value
            units.append(projected_unit)
        rows.append({"sample_id": record["sample_id"], "input": projected_input, "analysis_units": units})
    next_offset = offset + len(rows)
    result: dict[str, Any] = {
        "schema_version": PAGE_SCHEMA,
        "records": rows,
        "total_count": len(records),
        "next_cursor": None if next_offset >= len(records) else _page_binding(build_id, training_artifact_id, next_offset),
    }
    return result


def validate_result(value: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(value, dict):
        return make_report(["query result must be an object"], [])
    if value.get("schema_version") != RESULT_SCHEMA:
        errors.append(f"schema_version must be {RESULT_SCHEMA}")
    for field in ("source_population", "analysis_population", "match_count", "nonmatch_count"):
        if not isinstance(value.get(field), int) or isinstance(value.get(field), bool) or value[field] < 0:
            errors.append(f"{field} must be a non-negative integer")
    if all(isinstance(value.get(field), int) and not isinstance(value.get(field), bool) for field in ("analysis_population", "match_count", "nonmatch_count")):
        if value["match_count"] + value["nonmatch_count"] != value["analysis_population"]:
            errors.append("match_count plus nonmatch_count must equal analysis_population")
    for field in ("match_refs", "nonmatch_refs", "sample_references"):
        values = value.get(field)
        if not isinstance(values, list) or any(not isinstance(item, dict) or not isinstance(item.get("sample_id"), str) or not item["sample_id"] for item in values):
            errors.append(f"{field} must contain reference objects")
    operation = value.get("operation")
    if operation == "count":
        if value.get("count") != value.get("match_count"):
            errors.append("count result must equal match_count")
    elif operation in {"filter", "representative_examples"}:
        rows = value.get("rows")
        if not isinstance(rows, list):
            errors.append("row-bearing query result must contain rows")
            rows = []
        if value.get("returned_count") != len(rows):
            errors.append("returned_count must equal rows length")
        if not isinstance(value.get("projection"), list):
            errors.append("row-bearing query result must contain projection")
        if not isinstance(value.get("truncated"), bool):
            errors.append("row-bearing query result.truncated must be boolean")
    elif operation == "aggregate":
        groups = value.get("groups")
        if not isinstance(groups, list):
            errors.append("aggregate result.groups must be an array")
            groups = []
        if not isinstance(value.get("group_count"), int) or isinstance(value.get("group_count"), bool) or value.get("group_count", -1) < len(groups):
            errors.append("aggregate group_count must cover returned groups")
        if value.get("returned_count") != len(groups) or not isinstance(value.get("truncated"), bool):
            errors.append("aggregate returned_count/truncated is invalid")
    elif operation == "crosstab":
        table = value.get("table")
        if not isinstance(table, list):
            errors.append("crosstab result.table must be an array")
            table = []
        if not isinstance(value.get("row_count"), int) or isinstance(value.get("row_count"), bool) or value.get("row_count", -1) < len(table):
            errors.append("crosstab row_count must cover returned rows")
        if not isinstance(value.get("column_count"), int) or isinstance(value.get("column_count"), bool) or value.get("column_count", -1) < 0:
            errors.append("crosstab column_count must be non-negative")
        if value.get("returned_count") != len(table) or not isinstance(value.get("truncated"), bool):
            errors.append("crosstab returned_count/truncated is invalid")
    elif operation == "context":
        contexts = value.get("contexts")
        if not isinstance(contexts, list):
            errors.append("context result.contexts must be an array")
            contexts = []
        if not isinstance(value.get("context_count"), int) or isinstance(value.get("context_count"), bool) or value.get("context_count", -1) < len(contexts):
            errors.append("context_count must cover returned contexts")
        if value.get("returned_count") != len(contexts) or not isinstance(value.get("truncated"), bool):
            errors.append("context returned_count/truncated is invalid")
        if not isinstance(value.get("projection"), list):
            errors.append("context result must contain projection")
    return make_report(errors, [])


def validate_batch_result(value: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(value, dict) or set(value) != {"schema_version", "request_count", "results"}:
        return make_report([f"batch result must be an exact {BATCH_RESULT_SCHEMA} object"], [])
    if value.get("schema_version") != BATCH_RESULT_SCHEMA:
        errors.append(f"batch result schema_version must be {BATCH_RESULT_SCHEMA}")
    results = value.get("results")
    if not isinstance(results, list):
        errors.append("batch result.results must be an array")
        results = []
    if value.get("request_count") != len(results):
        errors.append("batch result.request_count must equal results length")
    seen: set[str] = set()
    for index, item in enumerate(results):
        if not isinstance(item, dict) or set(item) != {"query_id", "result"}:
            errors.append(f"results[{index}] must contain exactly query_id and result")
            continue
        query_id = item.get("query_id")
        if not isinstance(query_id, str) or not SAFE_QUERY_ID.fullmatch(query_id) or query_id in seen:
            errors.append(f"results[{index}].query_id must be a unique safe ID")
        else:
            seen.add(query_id)
        report = validate_result(item.get("result"))
        errors.extend(f"results[{index}].result: {message}" for message in report["errors"])
    return make_report(errors, [], [f"request_count={len(results)}"])


def validate_training_page(value: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(value, dict):
        return make_report(["query result must be an object"], [])
    if value.get("schema_version") != PAGE_SCHEMA:
        errors.append(f"schema_version must be {PAGE_SCHEMA}")
    records = value.get("records")
    if not isinstance(records, list) or any(not isinstance(item, dict) or not isinstance(item.get("sample_id"), str) or not item["sample_id"] for item in records):
        errors.append("records must contain objects with a non-empty sample_id")
    total = value.get("total_count")
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        errors.append("total_count must be a non-negative integer")
    cursor = value.get("next_cursor")
    if cursor is not None and not isinstance(cursor, str):
        errors.append("next_cursor must be null or a string")
    return make_report(errors, [])


def validate_analysis_result(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return make_report(["analysis result must be an object"], [])
    errors = []
    if value.get("schema_version") != ANALYSIS_RESULT_SCHEMA:
        errors.append(f"schema_version must be {ANALYSIS_RESULT_SCHEMA}")
    return make_report(errors, [])


def _auditor_input_scoped_record_fields(contract: dict[str, Any]) -> list[str]:
    """Record fields whose Task Contract pointer resolves inside the record input subtree."""
    names = []
    for name, declaration in contract.get("record_fields", {}).items():
        pointer = declaration.get("pointer")
        if isinstance(pointer, str) and (pointer == "/input" or pointer.startswith("/input/")):
            names.append(name)
    return sorted(names)


def _auditor_safe_capabilities(contract: dict[str, Any]) -> dict[str, Any]:
    """Capabilities mechanically tightened for Auditor delegations."""
    fields = ["record.sample_id"] + [f"record.{name}" for name in _auditor_input_scoped_record_fields(contract)]
    fields += [f"unit.{name}" for name in contract.get("analysis_units", {}).get("fields", {})]
    operations = [operation for operation in contract.get("query_operations", []) if operation in OPERATIONS]
    return {"fields": fields, "operations": operations, "task_contract": contract}


def _auditor_safe_rows(rows: Any, contract: dict[str, Any]) -> Any:
    """Project filter/representative_examples rows down to declared Auditor-visible fields only."""
    if not isinstance(rows, list):
        return rows
    safe_record = _auditor_input_scoped_record_fields(contract)
    safe_unit = list(contract.get("analysis_units", {}).get("fields", {}))
    projected = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        record_view = {}
        for name in safe_record:
            exists, value = _resolve_declared(row.get("record") or {}, f"record.{name}", contract)
            if exists:
                record_view[name] = value
        unit_view = None
        unit = row.get("unit")
        if isinstance(unit, dict):
            unit_view = {}
            for name in safe_unit:
                exists, value = _resolve_declared(row.get("record") or {}, f"unit.{name}", contract, unit=unit)
                if exists:
                    unit_view[name] = value
        projected.append({"sample_id": row.get("sample_id"), "unit_index": row.get("unit_index"), "record": record_view, "unit": unit_view})
    return projected


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a Task Contract-declared Training query under a delegation-bound authority")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--delegation-id", required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from scripts.annotation_common import configure_utf8_stdio
    configure_utf8_stdio()
    try:
        from scripts.semantic_stage_contract import QUERY_REQUESTS_DIR, QUERY_RESULTS_DIR, QUERY_RESULT_PATTERN
        from scripts.subagent_delegation import delegation_scratch, validate_runtime_delegation_context
        from scripts.artifact_registry import load_registry
        from scripts.build_state import validate_state
        from scripts.annotation_common import load_json, resolve_relative_path
        import re
        workspace = args.workspace.resolve(strict=True)
        # Round 4.3.3.3.1 §2.2 + §6-1: authorization first.  This touches only
        # authority metadata; no normalized Training payload or Task Contract
        # payload is read and no output is created before it succeeds.
        authority = validate_runtime_delegation_context(workspace, args.delegation_id)
        role = authority.get("role")
        stage = authority.get("stage")
        auditor_role = role == "rule_auditor"

        # Request/output must sit inside the delegation-bound deterministic scratch.
        scratch_root = Path(delegation_scratch(workspace, args.delegation_id))
        requests_dir = scratch_root / QUERY_REQUESTS_DIR
        results_dir = scratch_root / QUERY_RESULTS_DIR
        request_path = args.request.resolve()
        result_path = args.output.resolve()
        if not (request_path.parent == requests_dir.resolve() and re.fullmatch(r"query-\d{4}\.json", request_path.name)):
            raise ValueError("--request must be a query-NNNN.json inside the delegation-bound scratch queries/requests directory")
        if not (result_path.parent == results_dir.resolve() and re.fullmatch(r"query-\d{4}-result\.json", result_path.name)):
            raise ValueError("--output must be a query-NNNN-result.json inside the delegation-bound scratch queries/results directory")
        request_index = int(request_path.stem.split("-")[1])
        if result_path.name != QUERY_RESULT_PATTERN.format(index=request_index):
            raise ValueError("--output must pair with --request (same query index)")

        request = json.loads(request_path.read_text(encoding="utf-8"))
        is_batch = isinstance(request, dict) and request.get("schema_version") == BATCH_SCHEMA
        if isinstance(request, dict) and request.get("population") == PAGE_POPULATION and request.get("operation") == PAGE_OPERATION:
            if not auditor_role or stage not in {"rule_audit", "revision_audit"}:
                raise ValueError("training_audit_view/page is restricted to rule_auditor delegations in the current audit fan-out")

        state = load_json(workspace / "build_state.json")
        state_report = validate_state(state)
        if not state_report["valid"]:
            raise ValueError("invalid Build State: " + "; ".join(state_report["errors"]))
        registry = load_registry(workspace)
        entries = {item["artifact_id"]: item for item in registry["artifacts"]}
        def artifact_path(kind: str) -> Path:
            artifact_id = state.get("artifacts", {}).get(kind)
            if artifact_id not in entries:
                raise ValueError(f"registered {kind} is required")
            return resolve_relative_path(workspace, entries[artifact_id]["path"], must_exist=True)
        contract = load_json(artifact_path("dataset_task_contract"))
        contract_report = validate_task_contract(contract)
        if not contract_report["valid"]:
            raise ValueError("invalid Task Contract: " + "; ".join(contract_report["errors"]))
        capabilities = {"fields": contract["query_fields"], "operations": contract["query_operations"], "task_contract": contract}
        if auditor_role:
            capabilities = _auditor_safe_capabilities(contract)
        if is_batch:
            batch_report = validate_batch_request(request, capabilities)
            if not batch_report["valid"]:
                raise ValueError("invalid Training query batch: " + "; ".join(batch_report["errors"]))
        elif isinstance(request, dict) and request.get("operation") == PAGE_OPERATION:
            page_report = validate_page_request(request)
            if not page_report["valid"]:
                raise ValueError("invalid Training audit page request: " + "; ".join(page_report["errors"]))
        else:
            query_report = validate_request(request, capabilities)
            if not query_report["valid"]:
                raise ValueError("invalid Training query: " + "; ".join(query_report["errors"]))
        records = []
        records_path = artifact_path("normalized_training")
        if records_path.is_symlink() or not records_path.is_file():
            raise ValueError("normalized_training must be a non-symlink regular file")
        with records_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    records.append(json.loads(line))
        if is_batch:
            result = execute_batch(records, request, capabilities, contract)
            validation = validate_batch_result(result)
        elif isinstance(request, dict) and request.get("operation") == PAGE_OPERATION:
            result = execute_training_page(records, request, contract, build_id=state["build_id"], training_artifact_id=state["artifacts"]["normalized_training"])
            validation = validate_training_page(result)
        else:
            result = execute_query(records, request, capabilities, contract)
            validation = validate_result(result)
        if not validation["valid"]:
            raise ValueError("query result is invalid: " + "; ".join(validation["errors"]))
        dump_json(args.output, result)
        if is_batch:
            summary = {"schema_version": BATCH_RESULT_SCHEMA, "request_count": result["request_count"]}
        elif isinstance(request, dict) and request.get("operation") == PAGE_OPERATION:
            summary = {"schema_version": PAGE_SCHEMA, "record_count": len(result["records"]), "total_count": result["total_count"], "has_next": result["next_cursor"] is not None}
        else:
            summary = {
                "schema_version": RESULT_SCHEMA,
                "population": result["population"],
                "operation": result["operation"],
                "match_count": result["match_count"],
                "returned_count": result.get("returned_count", 0),
                "truncated": result.get("truncated", False),
            }
        print(json.dumps(summary, ensure_ascii=False, separators=(",", ":")))
        return 0
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, KeyError, IndexError) as exc:
        parser.exit(2, f"Training query failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
