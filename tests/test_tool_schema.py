"""Unit seam: bounded JSON Schema validation for untrusted MCP tool schemas (FR-11)."""

from __future__ import annotations

import pytest

from pda_security.schema import (
    MAX_SCHEMA_BYTES,
    MAX_SCHEMA_DEPTH,
    MAX_SCHEMA_NODES,
    MAX_VALIDATION_ERRORS,
    InstanceValidationError,
    SchemaError,
    schema_fingerprint,
    validate_instance,
    validate_tool_schema,
)


def test_tool_schema_accepts_local_refs_and_validates_instances() -> None:
    schema = {
        "type": "object",
        "$defs": {
            "item": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "label": {"type": "string"},
                },
                "required": ["id"],
            }
        },
        "properties": {
            "items": {"type": "array", "items": {"$ref": "#/$defs/item"}},
            "note": {"type": ["string", "null"]},
        },
        "required": ["items"],
        "additionalProperties": False,
    }
    assert validate_tool_schema(schema) == schema
    validate_instance({"items": [{"id": 1, "label": "ok"}], "note": None}, schema)
    validate_instance({"items": []}, schema)

    with pytest.raises(InstanceValidationError) as missing:
        validate_instance({}, schema)
    assert any("items: required" in error for error in missing.value.errors)

    with pytest.raises(InstanceValidationError) as wrong_type:
        validate_instance({"items": [{"id": "one"}]}, schema)
    assert any("type mismatch" in error for error in wrong_type.value.errors)

    with pytest.raises(InstanceValidationError) as extra:
        validate_instance({"items": [], "extra": True}, schema)
    assert any("additional property not allowed" in error for error in extra.value.errors)


@pytest.mark.parametrize(
    "schema",
    [
        "not-a-schema",
        None,
        [],
        {},
        {"type": "string"},
        {"type": "object", "patternProperties": {}},
        {"type": "object", "if": {"type": "object"}},
        {"type": "object", "dependencies": {"a": ["b"]}},
        {"type": "object", "additionalItems": False},
        {"type": "object", "customUnknownKeyword": True},
        {"type": "object", "$dynamicRef": "#meta"},
        {"type": "object", "$ref": "https://evil.example/schema.json"},
        {"type": "object", "$ref": "#/$defs/missing"},
        {"type": "object", "properties": {"x": {"type": "unknown"}}},
        {"type": "object", "required": ["a", "a"]},
        {"type": "object", "properties": {"x": {"type": "string", "pattern": "("}}},
        {"type": "object", "properties": {"x": {"type": "number", "minimum": "1"}}},
        {"type": "object", "additionalProperties": "no"},
        {"type": "object", "properties": {"x": {"type": "object", "required": "x"}}},
    ],
)
def test_tool_schema_fails_closed_on_invalid_or_unsupported_keywords(
    schema: object,
) -> None:
    with pytest.raises(SchemaError):
        validate_tool_schema(schema)


def test_tool_schema_enforces_size_depth_and_node_limits() -> None:
    oversized = {"type": "object", "description": "x" * MAX_SCHEMA_BYTES}
    with pytest.raises(SchemaError) as too_large:
        validate_tool_schema(oversized)
    assert too_large.value.code == "schema_too_large"

    deep: dict[str, object] = {"type": "object"}
    for _ in range(MAX_SCHEMA_DEPTH + 2):
        deep = {"type": "object", "properties": {"x": deep}}
    with pytest.raises(SchemaError) as too_deep:
        validate_tool_schema(deep)
    assert too_deep.value.code == "schema_too_deep"

    # Booleans keep the encoded size under the byte cap so the node limit triggers.
    many_nodes = {
        "type": "object",
        "allOf": [True] * (MAX_SCHEMA_NODES + 10),
    }
    with pytest.raises(SchemaError) as too_complex:
        validate_tool_schema(many_nodes)
    assert too_complex.value.code == "schema_too_complex"


def test_schema_fingerprint_is_canonical_and_order_independent() -> None:
    first = {
        "type": "object",
        "properties": {"a": {"type": "string"}, "b": {"type": "integer"}},
    }
    second = {
        "properties": {"b": {"type": "integer"}, "a": {"type": "string"}},
        "type": "object",
    }
    assert schema_fingerprint(first) == schema_fingerprint(second)
    assert schema_fingerprint(first) != schema_fingerprint(
        {
            "type": "object",
            "properties": {"a": {"type": "string"}, "b": {"type": "number"}},
        }
    )


def test_instance_validation_covers_supported_keywords() -> None:
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 2, "maxLength": 4, "pattern": "^[a-z]+$"},
            "count": {"type": "integer", "minimum": 1, "maximum": 10, "multipleOf": 2},
            "mode": {"enum": ["a", "b"]},
            "fixed": {"const": 7},
            "tags": {
                "type": "array",
                "minItems": 1,
                "maxItems": 2,
                "uniqueItems": True,
                "items": {"type": "string"},
            },
            "pair": {
                "type": "array",
                "prefixItems": [{"type": "integer"}, {"type": "string"}],
            },
            "choice": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
            "one": {"oneOf": [{"type": "number"}, {"type": "integer"}]},
            "both": {"allOf": [{"type": "integer"}, {"minimum": 0}]},
            "not_null": {"not": {"type": "null"}},
        },
        "required": ["name"],
        "additionalProperties": False,
    }
    validate_instance(
        {
            "name": "abc",
            "count": 4,
            "mode": "a",
            "fixed": 7,
            "tags": ["x", "y"],
            "pair": [1, "a"],
            "choice": "ok",
            "one": 1.5,
            "both": 2,
            "not_null": False,
        },
        schema,
    )

    failures = [
        {"name": "a"},
        {"name": "ABCD"},
        {"name": "abc", "count": 3},
        {"name": "abc", "count": 12},
        {"name": "abc", "mode": "c"},
        {"name": "abc", "fixed": 8},
        {"name": "abc", "tags": []},
        {"name": "abc", "tags": ["x", "x"]},
        {"name": "abc", "tags": ["x", "y", "z"]},
        {"name": "abc", "pair": ["1", "a"]},
        {"name": "abc", "choice": True},
        {"name": "abc", "one": True},
        {"name": "abc", "both": -1},
        {"name": "abc", "not_null": None},
    ]
    for value in failures:
        with pytest.raises(InstanceValidationError):
            validate_instance(value, schema)


def test_instance_validation_is_bounded_and_rejects_non_json_values() -> None:
    schema = {
        "type": "object",
        "properties": {
            f"p{index}": {"type": "integer"} for index in range(MAX_VALIDATION_ERRORS + 5)
        },
    }
    value = {f"p{index}": "bad" for index in range(MAX_VALIDATION_ERRORS + 5)}
    with pytest.raises(InstanceValidationError) as excinfo:
        validate_instance(value, schema)
    assert len(excinfo.value.errors) == MAX_VALIDATION_ERRORS

    with pytest.raises(InstanceValidationError) as non_json:
        validate_instance(
            {"value": {1, 2}},
            {"type": "object", "properties": {"value": {}}},
        )
    assert any("not a JSON value" in error for error in non_json.value.errors)

    deep_schema: dict[str, object] = {"type": "string"}
    for _ in range(70):
        deep_schema = {"type": "array", "items": deep_schema}
    deep_value: object = "x"
    for _ in range(70):
        deep_value = [deep_value]
    with pytest.raises(InstanceValidationError) as deep_error:
        validate_instance(deep_value, deep_schema)
    assert any("too deep" in error for error in deep_error.value.errors)
