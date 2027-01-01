"""Unit seam: best-effort JSON Schema instance validation for MCP tool schemas (FR-11, ADR-017)."""

from __future__ import annotations

import pytest

from pda_security.schema import (
    MAX_VALIDATION_ERRORS,
    MAX_VALIDATION_NODES,
    InstanceValidationError,
    accept_tool_schema,
    schema_fingerprint,
    validate_instance,
)


def test_accept_tool_schema_keeps_schemas_as_sent() -> None:
    schema = {
        "type": "object",
        "patternProperties": {"^x-": {"type": "string"}},
        "if": {"type": "object"},
        "$ref": "https://evil.example/schema.json",
        "customUnknownKeyword": True,
    }
    assert accept_tool_schema(schema) == schema
    assert accept_tool_schema({"type": "string"}) == {"type": "string"}
    assert accept_tool_schema(None) is None
    assert accept_tool_schema(["not", "a", "schema"]) is None
    assert accept_tool_schema("not-a-schema") is None


def test_instance_validation_follows_local_refs_and_rejects_mismatches() -> None:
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


def test_instance_validation_ignores_unimplemented_and_malformed_schema_parts() -> (
    None
):
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "pattern": "("},
            "count": {"type": "integer", "minimum": "1"},
            "choice": {"type": "unknown"},
            "ref": {"$ref": "https://evil.example/schema.json"},
            "missing": {"$ref": "#/$defs/missing"},
            "free": "not-a-schema",
        },
        "required": ["name", 5],
        "additionalProperties": "no",
        "patternProperties": {"^x-": {"type": "integer"}},
        "if": {"properties": {"name": {"const": "special"}}},
    }
    # Unimplemented or malformed schema parts are skipped, not treated as errors.
    validate_instance(
        {
            "name": "ok",
            "count": 2,
            "choice": "anything",
            "ref": 1,
            "missing": 1,
            "free": 1,
            "x-count": "not-an-integer",
        },
        schema,
    )
    with pytest.raises(InstanceValidationError) as missing:
        validate_instance({}, schema)
    assert any("name: required" in error for error in missing.value.errors)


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


def test_instance_validation_is_bounded_without_rejecting_data() -> None:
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
    # Beyond the depth bound validation stops instead of rejecting the data.
    validate_instance(deep_value, deep_schema)

    wide_schema = {
        "type": "object",
        "properties": {
            f"p{index}": {"type": "integer"} for index in range(MAX_VALIDATION_NODES)
        },
    }
    wide_value = {f"p{index}": 1 for index in range(MAX_VALIDATION_NODES)}
    # Beyond the node budget validation stops instead of rejecting the data.
    validate_instance(wide_value, wide_schema)
