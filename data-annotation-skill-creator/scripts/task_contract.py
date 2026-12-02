"""Validation and deterministic projection for Dataset Task Contract v1.

The contract is deliberately mechanical.  It describes where values live and
how a canonical Gold projection is serialized into the public output; it never
describes what a label means.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
from pathlib import Path
from typing import Any, Iterable

try:
    from .annotation_common import dump_json, load_json, make_report
except ImportError:  # pragma: no cover
    from annotation_common import dump_json, load_json, make_report


SCHEMA = "creator-dataset-task-contract-v1"
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
XML_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
NODE_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}
FIELD_TYPES = NODE_TYPES
TOP_LEVEL = {
    "schema_version", "dataset_id", "task_id", "data_language",
    "guidance_language", "targets", "input_contract", "gold_contract",
    "public_output_contract", "immutable_bindings", "record_fields",
    "analysis_units", "output_representation", "query_fields",
    "query_operations", "examples",
}
OPERATIONS = {"filter", "count", "aggregate", "representative_examples", "crosstab", "context"}
REPRESENTATIONS = {"unit_array", "inline_tagged_text"}


class TaskContractError(ValueError):
    pass


def _decode_pointer(pointer: Any) -> list[str]:
    if pointer == "":
        return []
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise TaskContractError("JSON Pointer must be empty or start with '/'")
    tokens: list[str] = []
    for raw in pointer[1:].split("/"):
        index = 0
        while index < len(raw):
            if raw[index] == "~":
                if index + 1 >= len(raw) or raw[index + 1] not in {"0", "1"}:
                    raise TaskContractError("JSON Pointer contains an invalid escape")
                index += 2
            else:
                index += 1
        tokens.append(raw.replace("~1", "/").replace("~0", "~"))
    return tokens


def resolve_pointer(value: Any, pointer: str) -> Any:
    current = value
    for token in _decode_pointer(pointer):
        if isinstance(current, dict):
            if token not in current:
                raise KeyError(token)
            current = current[token]
        elif isinstance(current, list):
            if token == "-" or not token.isdigit() or (token != "0" and token.startswith("0")):
                raise KeyError(token)
            index = int(token)
            if index >= len(current):
                raise IndexError(index)
            current = current[index]
        else:
            raise KeyError(token)
    return current


def _node_type(value: Any) -> str:
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "unknown"


def _type_matches(value: Any, expected: str) -> bool:
    actual = _node_type(value)
    if expected == "number":
        return actual in {"integer", "number"}
    return actual == expected


def _validate_node(node: Any, pointer: str, targets: set[str], errors: list[str]) -> None:
    if not isinstance(node, dict):
        errors.append(f"{pointer} must be an object")
        return
    allowed = {"type", "required", "properties", "items", "additional_properties", "enum", "enum_ref"}
    extra = sorted(set(node) - allowed)
    if extra:
        errors.append(f"{pointer} has unknown DSL fields: {extra}")
    kind = node.get("type")
    if kind not in NODE_TYPES:
        errors.append(f"{pointer}.type must be one of {sorted(NODE_TYPES)}")
        return
    if "enum" in node:
        enum = node["enum"]
        if not isinstance(enum, list) or not enum or len(enum) != len({json.dumps(item, ensure_ascii=False, sort_keys=True) for item in enum}):
            errors.append(f"{pointer}.enum must be a non-empty unique array")
        elif any(not _type_matches(item, kind) for item in enum):
            errors.append(f"{pointer}.enum values must match {kind}")
    if "enum_ref" in node and node.get("enum_ref") != "targets":
        errors.append(f"{pointer}.enum_ref must be targets")
    if node.get("enum_ref") == "targets" and kind != "string":
        errors.append(f"{pointer}.enum_ref=targets requires type string")
    if kind == "object":
        properties = node.get("properties", {})
        required = node.get("required", [])
        if not isinstance(properties, dict):
            errors.append(f"{pointer}.properties must be an object")
            properties = {}
        if not isinstance(required, list) or len(required) != len(set(required)) or not all(isinstance(item, str) and item in properties for item in required):
            errors.append(f"{pointer}.required must name unique properties")
        if not isinstance(node.get("additional_properties", False), bool):
            errors.append(f"{pointer}.additional_properties must be boolean")
        for key, child in properties.items():
            if not isinstance(key, str) or not key:
                errors.append(f"{pointer}.properties contains an invalid key")
            _validate_node(child, f"{pointer}.properties.{key}", targets, errors)
    elif kind == "array":
        if "items" not in node:
            errors.append(f"{pointer}.items is required for array")
        else:
            _validate_node(node["items"], f"{pointer}.items", targets, errors)
    else:
        for field in ("required", "properties", "items", "additional_properties"):
            if field in node:
                errors.append(f"{pointer}.{field} is only valid for object/array nodes")


def _declared_node(root: Any, pointer: str) -> Any:
    return resolve_pointer(root, pointer)


def _validate_field_declaration(value: Any, prefix: str, targets: set[str], errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append(f"{prefix} must be an object")
        return
    if set(value) - {"pointer", "type", "enum_ref"}:
        errors.append(f"{prefix} has unknown fields")
    pointer = value.get("pointer")
    kind = value.get("type")
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        errors.append(f"{prefix}.pointer must be a JSON Pointer")
    if kind not in FIELD_TYPES:
        errors.append(f"{prefix}.type is invalid")
    if "enum_ref" in value and value.get("enum_ref") != "targets":
        errors.append(f"{prefix}.enum_ref must be targets")
    if value.get("enum_ref") == "targets" and kind != "string":
        errors.append(f"{prefix}.enum_ref=targets requires string type")


def _validate_representation(contract: dict[str, Any], errors: list[str]) -> None:
    rep = contract.get("output_representation")
    if not isinstance(rep, dict):
        errors.append("output_representation must be an object")
        return
    kind = rep.get("kind")
    if kind not in REPRESENTATIONS:
        errors.append(f"output_representation.kind must be one of {sorted(REPRESENTATIONS)}")
        return
    source = rep.get("source_units")
    if not isinstance(source, dict):
        errors.append("output_representation.source_units must be an object")
        return
    source_path = source.get("path")
    if not isinstance(source_path, str) or not source_path.startswith("/"):
        errors.append("output_representation.source_units.path must be a JSON Pointer")
    fields = source.get("fields")
    if not isinstance(fields, dict):
        errors.append("output_representation.source_units.fields must be an object")
        fields = {}
    required_roles = {"target", "surface", "start", "end"}
    if set(fields) != required_roles:
        errors.append("output_representation.source_units.fields must contain target/surface/start/end")
    for role, pointer in fields.items():
        if not isinstance(pointer, str) or not pointer.startswith("/"):
            errors.append(f"output_representation.source_units.fields.{role} must be a JSON Pointer")
    output_pointer = rep.get("output_pointer")
    if not isinstance(output_pointer, str) or not output_pointer.startswith("/"):
        errors.append("output_representation.output_pointer must be a JSON Pointer")
    if rep.get("ordering") != "source_span_order":
        errors.append("output_representation.ordering must be source_span_order")
    if isinstance(output_pointer, str) and output_pointer.startswith("/"):
        try:
            output_node = _node_at_path(contract.get("public_output_contract"), output_pointer)
            expected = "array" if kind == "unit_array" else "string"
            if not isinstance(output_node, dict) or output_node.get("type") != expected:
                errors.append(f"output_representation.output_pointer must resolve to {expected}")
        except (KeyError, IndexError, TaskContractError, TypeError):
            errors.append("output_representation.output_pointer is absent from public_output_contract")
    if kind == "unit_array":
        bindings = rep.get("item_field_bindings")
        if not isinstance(bindings, dict) or not bindings:
            errors.append("unit_array.item_field_bindings must be a non-empty object")
        elif any(not isinstance(key, str) or not isinstance(value, str) or not value.startswith("unit.") for key, value in bindings.items()):
            errors.append("unit_array.item_field_bindings must map output fields to unit.* roles")
        else:
            output_node = _node_at_path(contract.get("public_output_contract"), output_pointer) if isinstance(output_pointer, str) else None
            if isinstance(output_node, dict) and isinstance(output_node.get("items"), dict):
                output_properties = output_node["items"].get("properties", {})
                for output_field in bindings:
                    if output_field not in output_properties:
                        errors.append(f"unit_array output field is absent from public_output item schema: {output_field}")
                required_item_fields = set(output_node["items"].get("required", []))
                missing_item_bindings = sorted(required_item_fields - set(bindings))
                if missing_item_bindings:
                    errors.append(
                        "unit_array required output item fields lack producers: "
                        + ", ".join(missing_item_bindings)
                    )
    else:
        if rep.get("tag_style") != "target_id_xml_element":
            errors.append("inline_tagged_text.tag_style is invalid")
        if rep.get("span_policy") != "flat_non_overlapping":
            errors.append("inline_tagged_text.span_policy is invalid")
        if not isinstance(rep.get("source_text_field"), str) or not rep["source_text_field"].startswith("record."):
            errors.append("inline_tagged_text.source_text_field must reference record.*")
        elif rep["source_text_field"].removeprefix("record.") not in contract.get("record_fields", {}):
            errors.append("inline_tagged_text.source_text_field must reference a declared record field")
        targets = contract.get("targets", [])
        if isinstance(targets, list):
            for target in targets:
                if not isinstance(target, str) or not XML_ID_RE.fullmatch(target) or target.lower().startswith("xml"):
                    errors.append(f"target {target!r} is not safe for XML tag representation")
    # Source role pointers are data-shaped pointers relative to a single Gold
    # unit; the Gold contract is the sole type authority for them.
    if isinstance(source_path, str) and source_path.startswith("/") and isinstance(fields, dict):
        try:
            source_node = _node_at_path(contract.get("gold_contract"), source_path)
            item_node = source_node.get("items") if isinstance(source_node, dict) else None
            if not isinstance(source_node, dict) or source_node.get("type") != "array" or not isinstance(item_node, dict):
                errors.append("output_representation.source_units.path must resolve to an array")
            else:
                expected_types = {"target": "string", "surface": "string", "start": "integer", "end": "integer"}
                for role, pointer in fields.items():
                    try:
                        node = _node_at_path(item_node, pointer)
                        if not isinstance(node, dict) or node.get("type") != expected_types.get(role):
                            errors.append(f"source_units.fields.{role} has the wrong Gold type")
                        if role == "target" and isinstance(node, dict) and node.get("enum_ref") != "targets":
                            errors.append("source_units.fields.target must resolve to enum_ref=targets")
                    except (KeyError, IndexError, TaskContractError, TypeError):
                        errors.append(f"source_units.fields.{role} is absent from Gold unit contract")
        except (KeyError, IndexError, TaskContractError, TypeError):
            errors.append("output_representation.source_units.path is absent from gold_contract")


def _pointer_tokens(pointer: str) -> tuple[str, ...]:
    return tuple(_decode_pointer(pointer))


def _is_prefix(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    return len(left) <= len(right) and left == right[:len(left)]


def _schema_leaves(
    node: Any,
    prefix: tuple[str, ...] = (),
    *,
    ancestors_required: bool = True,
) -> list[tuple[tuple[str, ...], bool]]:
    if not isinstance(node, dict):
        return []
    if node.get("type") == "object":
        required = set(node.get("required", []))
        leaves: list[tuple[tuple[str, ...], bool]] = []
        for name, child in node.get("properties", {}).items():
            child_required = ancestors_required and name in required
            leaves.extend(
                _schema_leaves(
                    child,
                    prefix + (name,),
                    ancestors_required=child_required,
                )
            )
        return leaves
    if node.get("type") == "array":
        # An array node is a leaf from the producer's perspective; its item
        # fields are produced by the representation itself.
        return [(prefix, ancestors_required)]
    return [(prefix, ancestors_required)]


def _validate_producer_declarations(contract: dict[str, Any], errors: list[str]) -> None:
    public = contract.get("public_output_contract")
    bindings = contract.get("immutable_bindings")
    rep = contract.get("output_representation")
    if not isinstance(public, dict) or not isinstance(bindings, list) or not isinstance(rep, dict):
        return
    producers: list[tuple[str, tuple[str, ...]]] = []
    for index, binding in enumerate(bindings):
        if not isinstance(binding, dict):
            continue
        inp, out = binding.get("input_pointer"), binding.get("output_pointer")
        if not isinstance(inp, str) or not isinstance(out, str):
            continue
        try:
            input_node = _node_at_path(contract.get("input_contract"), inp)
            output_node = _node_at_path(public, out)
            if not isinstance(input_node, dict) or not isinstance(output_node, dict) or input_node.get("type") != output_node.get("type"):
                errors.append(f"immutable_bindings[{index}] input/output types are incompatible")
            producers.append((f"binding[{index}]", _pointer_tokens(out)))
        except (KeyError, IndexError, TaskContractError, TypeError):
            errors.append(f"immutable_bindings[{index}] pointer is absent from its contract")
    out = rep.get("output_pointer")
    if isinstance(out, str):
        try:
            _node_at_path(public, out)
            producers.append(("output_representation", _pointer_tokens(out)))
        except (KeyError, IndexError, TaskContractError, TypeError):
            pass
    for i, (name_a, path_a) in enumerate(producers):
        for name_b, path_b in producers[i + 1:]:
            if _is_prefix(path_a, path_b) or _is_prefix(path_b, path_a):
                errors.append(f"public-output producers overlap: {name_a} and {name_b}")
    required_leaves = _schema_leaves(public)
    for leaf, required in required_leaves:
        if required and not any(_is_prefix(path, leaf) for _, path in producers):
            errors.append("required public-output leaf has no producer: /" + "/".join(leaf))


def validate_task_contract(value: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(value, dict):
        return make_report(["Task Contract must be an object"], [])
    missing = sorted(TOP_LEVEL - set(value))
    extra = sorted(set(value) - TOP_LEVEL)
    if missing:
        errors.append(f"Task Contract missing fields: {missing}")
    if extra:
        errors.append(f"Task Contract has unknown top-level fields: {extra}")
    if value.get("schema_version") != SCHEMA:
        errors.append(f"schema_version must be {SCHEMA}")
    for field in ("dataset_id", "task_id"):
        if not isinstance(value.get(field), str) or not value[field].strip():
            errors.append(f"{field} must be a non-empty string")
    for field in ("data_language", "guidance_language"):
        if not isinstance(value.get(field), str) or not LANGUAGE_RE.fullmatch(value[field]):
            errors.append(f"{field} must be a language tag")
    targets = value.get("targets")
    target_set: set[str] = set()
    if not isinstance(targets, list) or not targets or any(not isinstance(item, str) or not ID_RE.fullmatch(item) for item in targets):
        errors.append("targets must be a non-empty array of stable IDs")
    else:
        if targets != sorted(targets):
            errors.append("targets must be ASCII-sorted")
        if len(targets) != len(set(targets)):
            errors.append("targets must be unique")
        target_set = set(targets)
    for field in ("input_contract", "gold_contract", "public_output_contract"):
        _validate_node(value.get(field), field, target_set, errors)
    for field in ("record_fields",):
        declarations = value.get(field)
        if not isinstance(declarations, dict) or not declarations:
            errors.append(f"{field} must be a non-empty object")
        else:
            for name, declaration in declarations.items():
                if not isinstance(name, str) or not name or "." in name:
                    errors.append(f"{field} field names must be non-empty simple IDs")
                _validate_field_declaration(declaration, f"{field}.{name}", target_set, errors)
                if isinstance(declaration, dict) and isinstance(declaration.get("pointer"), str) and isinstance(declaration.get("type"), str):
                    pointer = declaration["pointer"]
                    try:
                        if pointer == "/sample_id":
                            node = {"type": "string"}
                        elif pointer.startswith("/input"):
                            suffix = pointer.removeprefix("/input") or ""
                            node = _node_at_path(value.get("input_contract"), suffix)
                        elif pointer.startswith("/gold"):
                            suffix = pointer.removeprefix("/gold") or ""
                            node = _node_at_path(value.get("gold_contract"), suffix)
                        elif pointer.startswith("/public_output"):
                            suffix = pointer.removeprefix("/public_output") or ""
                            node = _node_at_path(value.get("public_output_contract"), suffix)
                        elif pointer.startswith("/source/"):
                            node = None  # source provenance is dataset-side opaque but typed by this declaration
                        else:
                            raise KeyError(pointer)
                        if isinstance(node, dict) and node.get("type") is not None and node.get("type") != declaration["type"]:
                            errors.append(f"{field}.{name}.type disagrees with its contract node")
                    except (KeyError, IndexError, TaskContractError, TypeError):
                        errors.append(f"{field}.{name}.pointer is absent from its contract root")
    units = value.get("analysis_units")
    if not isinstance(units, dict) or set(units) != {"path", "fields"}:
        errors.append("analysis_units must contain exactly path and fields")
    else:
        if units.get("path") != "/analysis_units":
            errors.append("analysis_units.path must be /analysis_units")
        fields = units.get("fields")
        if not isinstance(fields, dict) or "target" not in fields:
            errors.append("analysis_units.fields.target is required")
        elif isinstance(fields, dict):
            for name, declaration in fields.items():
                _validate_field_declaration(declaration, f"analysis_units.fields.{name}", target_set, errors)
            target_decl = fields.get("target")
            if isinstance(target_decl, dict) and (target_decl.get("type") != "string" or target_decl.get("enum_ref") != "targets"):
                errors.append("analysis_units.fields.target must be string with enum_ref=targets")
    bindings = value.get("immutable_bindings")
    if not isinstance(bindings, list):
        errors.append("immutable_bindings must be an array")
    else:
        seen: set[str] = set()
        for index, item in enumerate(bindings):
            prefix = f"immutable_bindings[{index}]"
            if not isinstance(item, dict) or set(item) != {"input_pointer", "output_pointer"}:
                errors.append(f"{prefix} must contain input_pointer/output_pointer")
                continue
            inp, out = item["input_pointer"], item["output_pointer"]
            if not isinstance(inp, str) or not inp.startswith("/") or not isinstance(out, str) or not out.startswith("/"):
                errors.append(f"{prefix} pointers are invalid")
            if out in seen:
                errors.append(f"duplicate immutable output pointer: {out}")
            seen.add(out)
    query_fields = value.get("query_fields")
    declared_record_fields = {f"record.{name}" for name in value.get("record_fields", {})} if isinstance(value.get("record_fields"), dict) else set()
    declared_unit_fields = {f"unit.{name}" for name in value.get("analysis_units", {}).get("fields", {})} if isinstance(value.get("analysis_units"), dict) and isinstance(value.get("analysis_units", {}).get("fields"), dict) else set()
    if not isinstance(query_fields, list) or len(query_fields) != len(set(query_fields)) or not all(isinstance(item, str) and item in declared_record_fields | declared_unit_fields for item in query_fields):
        errors.append("query_fields must contain unique record.* or unit.* references")
    if not isinstance(value.get("query_operations"), list) or not value["query_operations"] or any(item not in OPERATIONS for item in value["query_operations"]):
        errors.append(f"query_operations must use only {sorted(OPERATIONS)}")
    examples = value.get("examples")
    if examples != {"policy": "omit", "maximum": 0}:
        errors.append("Task Contract v1 examples must be exactly policy=omit, maximum=0")
    _validate_representation(value, errors)
    _validate_producer_declarations(value, errors)
    return make_report(errors, [])


def _node_at_path(node: Any, pointer: str) -> Any:
    """Resolve a contract-schema pointer.

    Contract authors use data-shaped pointers (``/annotation``) rather than
    exposing the DSL's implementation detail (``/properties/annotation``).
    Explicit ``/properties``/``/items`` pointers remain accepted for callers
    that need them.  This keeps the public contract readable while retaining
    deterministic schema validation.
    """
    tokens = _decode_pointer(pointer)
    current = node
    for token in tokens:
        if isinstance(current, dict) and current.get("type") == "object" and token not in {"properties", "items"}:
            properties = current.get("properties", {})
            if token in properties:
                current = properties[token]
                continue
        if isinstance(current, dict) and token in current:
            current = current[token]
            continue
        raise KeyError(token)
    return current


def _assert_contract_value(value: Any, node: dict[str, Any], targets: set[str], location: str) -> None:
    kind = node["type"]
    if not _type_matches(value, kind):
        raise TaskContractError(f"{location} must be {kind}")
    if "enum" in node and value not in node["enum"]:
        raise TaskContractError(f"{location} is not in the declared enum")
    if node.get("enum_ref") == "targets" and value not in targets:
        raise TaskContractError(f"{location} is not a declared target")
    if kind == "object":
        properties = node.get("properties", {})
        for required in node.get("required", []):
            if required not in value:
                raise TaskContractError(f"{location}.{required} is required")
        if node.get("additional_properties") is False:
            extra = set(value) - set(properties)
            if extra:
                raise TaskContractError(f"{location} has extra fields: {sorted(extra)}")
        for key, child in properties.items():
            if key in value:
                _assert_contract_value(value[key], child, targets, f"{location}.{key}")
    elif kind == "array":
        for index, item in enumerate(value):
            _assert_contract_value(item, node["items"], targets, f"{location}[{index}]")


def _producer_paths(contract: dict[str, Any]) -> tuple[set[str], set[str]]:
    bindings = contract.get("immutable_bindings", [])
    immutable = {item["output_pointer"] for item in bindings if isinstance(item, dict) and isinstance(item.get("output_pointer"), str)}
    rep = contract["output_representation"]
    representation = {rep["output_pointer"]}
    return immutable, representation


def _check_producers(public_output: Any, contract: dict[str, Any]) -> None:
    immutable, representation = _producer_paths(contract)
    if immutable & representation or len(immutable) != len(contract.get("immutable_bindings", [])):
        raise TaskContractError("public-output producers overlap or duplicate")
    public_node = contract["public_output_contract"]
    for pointer in immutable | representation:
        try:
            _node_at_path(public_node, pointer)
        except (KeyError, IndexError, TaskContractError) as exc:
            raise TaskContractError(f"producer path is absent from public_output_contract: {pointer}") from exc
    if not isinstance(public_output, dict):
        raise TaskContractError("public_output must be an object")


def reconstruct_public_output(record: dict[str, Any], contract: dict[str, Any]) -> dict[str, Any]:
    validation = validate_task_contract(contract)
    if not validation["valid"]:
        raise TaskContractError("invalid Task Contract: " + "; ".join(validation["errors"]))
    targets = set(contract["targets"])
    _assert_contract_value(record.get("input"), contract["input_contract"], targets, "input")
    _assert_contract_value(record.get("gold"), contract["gold_contract"], targets, "gold")
    _assert_contract_value(record.get("public_output"), contract["public_output_contract"], targets, "public_output")
    _check_producers(record["public_output"], contract)
    result: dict[str, Any] = {}
    for binding in contract["immutable_bindings"]:
        try:
            source = resolve_pointer(record["input"], binding["input_pointer"])
            source_present = True
        except (KeyError, IndexError, TaskContractError):
            source = None
            source_present = False
        try:
            target = resolve_pointer(record["public_output"], binding["output_pointer"])
            target_present = True
        except (KeyError, IndexError, TaskContractError):
            target = None
            target_present = False
        if source_present != target_present:
            raise TaskContractError(f"optional immutable binding presence mismatch at {binding['output_pointer']}")
        if not source_present:
            continue
        if source != target:
            raise TaskContractError(f"immutable binding mismatch at {binding['output_pointer']}")
        _set_pointer(result, binding["output_pointer"], source)
    rep = contract["output_representation"]
    source_units = resolve_pointer(record["gold"], rep["source_units"]["path"])
    if not isinstance(source_units, list):
        raise TaskContractError("output representation source_units must resolve to an array")
    fields = rep["source_units"]["fields"]
    extracted: list[dict[str, Any]] = []
    for index, unit in enumerate(source_units):
        if not isinstance(unit, dict):
            raise TaskContractError(f"gold source unit {index} must be an object")
        values = {role: resolve_pointer(unit, pointer) for role, pointer in fields.items()}
        if values["target"] not in targets or not isinstance(values["surface"], str) or not isinstance(values["start"], int) or isinstance(values["start"], bool) or not isinstance(values["end"], int) or isinstance(values["end"], bool):
            raise TaskContractError(f"gold source unit {index} has invalid typed fields")
        extracted.append(values | {"_index": index})
    extracted.sort(key=lambda item: (item["start"], item["end"], item["_index"]))
    if rep["kind"] == "unit_array":
        value: list[dict[str, Any]] = []
        for unit in extracted:
            item: dict[str, Any] = {}
            for output_field, source_field in rep["item_field_bindings"].items():
                role = source_field.removeprefix("unit.")
                if role not in unit:
                    raise TaskContractError(f"unknown output unit role: {role}")
                item[output_field] = unit[role]
            value.append(item)
        _set_pointer(result, rep["output_pointer"], value)
    else:
        source_text = resolve_pointer(record, _record_pointer_for_field(contract, rep["source_text_field"]))
        if not isinstance(source_text, str):
            raise TaskContractError("inline source text must be a string")
        previous_end = 0
        chunks: list[str] = []
        for unit in extracted:
            start, end = unit["start"], unit["end"]
            if not (0 <= start < end <= len(source_text)) or source_text[start:end] != unit["surface"]:
                raise TaskContractError("inline source span is out of bounds or surface-mismatched")
            if start < previous_end:
                raise TaskContractError("inline spans overlap")
            chunks.append(source_text[previous_end:start])
            chunks.append(f"<{unit['target']}>{unit['surface']}</{unit['target']}>")
            previous_end = end
        chunks.append(source_text[previous_end:])
        _set_pointer(result, rep["output_pointer"], "".join(chunks))
    _assert_contract_value(result, contract["public_output_contract"], targets, "reconstructed public_output")
    return result


def empty_declared_source_units(record: dict[str, Any], contract: dict[str, Any]) -> dict[str, Any]:
    """Round 4.3.3.1: generic non-perfect prediction authority.

    Return a deep copy of *record* whose declared ``source_units`` array —
    resolved inside ``gold`` by the Task Contract's own JSON Pointer — is
    exactly ``[]``.  Fails closed when the pointer does not resolve to an
    array.  No dataset-specific field names ever appear here.
    """
    path = contract["output_representation"]["source_units"]["path"]
    mutated = copy.deepcopy(record)
    gold = mutated.get("gold")
    if not isinstance(gold, dict):
        raise TaskContractError("record.gold must be an object to empty its source units")
    tokens = _decode_pointer(path)
    if not tokens:
        raise TaskContractError("source_units pointer cannot be the document root")
    current: Any = gold
    for token in tokens[:-1]:
        if isinstance(current, list):
            try:
                current = current[int(token)]
            except (ValueError, IndexError) as exc:
                raise TaskContractError(f"source_units pointer does not resolve at {token!r}") from exc
        elif isinstance(current, dict):
            current = current.get(token)
        else:
            raise TaskContractError("source_units pointer traverses a scalar")
        if current is None:
            raise TaskContractError(f"source_units pointer does not resolve at {token!r}")
    last = tokens[-1]
    if isinstance(current, list):
        try:
            index = int(last)
        except ValueError as exc:
            raise TaskContractError("source_units pointer must index an array") from exc
        if not isinstance(current[index], list):
            raise TaskContractError("declared source_units must be an array to empty")
        current[index] = []
    elif isinstance(current, dict):
        if not isinstance(current.get(last), list):
            raise TaskContractError("declared source_units must be an array to empty")
        current[last] = []
    else:
        raise TaskContractError("source_units pointer parent must be a container")
    return mutated


def _record_pointer_for_field(contract: dict[str, Any], field_ref: str) -> str:
    if not isinstance(field_ref, str) or not field_ref.startswith("record."):
        raise TaskContractError("field reference must be record.*")
    name = field_ref.removeprefix("record.")
    declaration = contract["record_fields"].get(name)
    if not isinstance(declaration, dict):
        raise TaskContractError(f"unknown record field: {field_ref}")
    return declaration["pointer"]


def _set_pointer(document: dict[str, Any], pointer: str, value: Any) -> None:
    tokens = _decode_pointer(pointer)
    if not tokens:
        raise TaskContractError("producer pointer cannot be the document root")
    current: dict[str, Any] = document
    for token in tokens[:-1]:
        child = current.get(token)
        if not isinstance(child, dict):
            child = {}
            current[token] = child
        current = child
    current[tokens[-1]] = value


def validate_record_against_contract(record: Any, contract: dict[str, Any], *, partition: str) -> None:
    if not isinstance(record, dict):
        raise TaskContractError("Unified record must be an object")
    if set(record) != {"sample_id", "input", "gold", "public_output", "analysis_units", "source"}:
        raise TaskContractError("Unified record does not have the exact six-field envelope")
    if not isinstance(record["sample_id"], str) or not record["sample_id"].strip():
        raise TaskContractError("sample_id must be non-empty")
    if not isinstance(record["source"], dict) or record["source"].get("partition") != partition:
        raise TaskContractError("source.partition mismatch")
    validation = validate_task_contract(contract)
    if not validation["valid"]:
        raise TaskContractError("invalid Task Contract: " + "; ".join(validation["errors"]))
    targets = set(contract["targets"])
    _assert_contract_value(record["input"], contract["input_contract"], targets, "input")
    _assert_contract_value(record["gold"], contract["gold_contract"], targets, "gold")
    _assert_contract_value(record["public_output"], contract["public_output_contract"], targets, "public_output")
    units = record["analysis_units"]
    if not isinstance(units, list) or not all(isinstance(item, dict) for item in units):
        raise TaskContractError("analysis_units must be an object array")
    unit_decl = contract["analysis_units"]["fields"]
    for index, unit in enumerate(units):
        for name, declaration in unit_decl.items():
            try:
                actual = resolve_pointer(unit, declaration["pointer"])
            except (KeyError, IndexError, TaskContractError) as exc:
                raise TaskContractError(f"analysis_units[{index}].{name} pointer cannot be resolved") from exc
            if not _type_matches(actual, declaration["type"]):
                raise TaskContractError(f"analysis_units[{index}].{name} has wrong type")
            if declaration.get("enum_ref") == "targets" and actual not in targets:
                raise TaskContractError(f"analysis_units[{index}].{name} is not a declared target")
    reconstructed = reconstruct_public_output(record, contract)
    if reconstructed != record["public_output"]:
        raise TaskContractError("public_output does not match deterministic Gold representation")


def validate_records(records: Iterable[Any], contract: dict[str, Any], *, partition: str) -> dict[str, Any]:
    errors: list[str] = []
    ids: set[str] = set()
    count = 0
    for index, record in enumerate(records):
        try:
            validate_record_against_contract(record, contract, partition=partition)
            sample_id = record["sample_id"]
            if sample_id in ids:
                raise TaskContractError("duplicate sample_id")
            ids.add(sample_id)
            count += 1
        except (TaskContractError, KeyError, IndexError, TypeError) as exc:
            errors.append(f"{partition}[{index}]: {exc}")
    return {**make_report(errors, []), "record_count": count, "sample_ids": sorted(ids)}


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a Dataset Task Contract v1")
    parser.add_argument("contract", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        report = validate_task_contract(load_json(args.contract))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        parser.exit(2, f"task contract validation failed: {exc}\n")
    if args.output:
        dump_json(args.output, report)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("VALID" if report["valid"] else "INVALID")
        for error in report["errors"]:
            print(f"ERROR: {error}")
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
