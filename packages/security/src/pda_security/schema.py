"""Bounded JSON Schema instance validation for MCP tool schemas (FR-11, ADR-017).

The schema document is an external spec, like an OpenAPI document: it is
stored and used as-is for best-effort instance validation. It is never
validated or rejected as a condition for using the tool (ADR-017): keywords
this validator does not implement, malformed constraints and unresolvable
references are ignored, not treated as errors. Network and external ``$ref``
values are never resolved; only local JSON Pointers inside the same schema
document are followed. Every traversal is bounded by depth, node and error
limits; exceeding a limit stops validation instead of rejecting the data.
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import re
from collections.abc import Mapping
from typing import TypeGuard, cast
from urllib.parse import unquote

MAX_SCHEMA_BYTES = 32768
MAX_INSTANCE_DEPTH = 64
MAX_VALIDATION_NODES = 20000
MAX_VALIDATION_ERRORS = 20
MAX_REF_DEPTH = 32

_TYPES = frozenset(
    {"object", "array", "string", "number", "integer", "boolean", "null"}
)


class SchemaError(ValueError):
    """A schema value is not plain JSON."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class InstanceValidationError(ValueError):
    """An argument or result instance does not match the tool schema."""

    def __init__(self, errors: tuple[str, ...]) -> None:
        super().__init__("schema_mismatch")
        self.errors = errors


def _canonical_json(value: object) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise SchemaError("schema_invalid") from exc


def schema_fingerprint(schema: Mapping[str, object]) -> str:
    encoded = _canonical_json(dict(schema)).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def accept_tool_schema(raw: object) -> dict[str, object] | None:
    """Return the schema mapping exactly as the MCP server sent it, or None.

    The schema is never validated or rejected (ADR-017); validation only ever
    happens between an instance and the parts of this schema it understands.
    """
    if not isinstance(raw, Mapping):
        return None
    return dict(cast(Mapping[str, object], raw))


def _is_number(value: object) -> TypeGuard[int | float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_integer(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value) and value.is_integer()


def _type_matches(value: object, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, Mapping)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "number":
        return _is_number(value)
    if expected == "integer":
        return _is_integer(value)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return False


def _resolve_pointer(root: object, ref: str) -> object:
    if not ref.startswith("#"):
        raise SchemaError("schema_ref_external")
    pointer = ref[1:]
    if pointer == "":
        return root
    if not pointer.startswith("/"):
        raise SchemaError("schema_ref_invalid")
    current: object = root
    for raw in pointer[1:].split("/"):
        segment = unquote(raw).replace("~1", "/").replace("~0", "~")
        if isinstance(current, Mapping) and segment in current:
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit():
            index = int(segment)
            if index >= len(current):
                raise SchemaError("schema_ref_invalid")
            current = current[index]
        else:
            raise SchemaError("schema_ref_invalid")
    return current


@functools.lru_cache(maxsize=256)
def _compile_pattern(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


class _LimitExceeded(Exception):
    pass


class _InstanceValidator:
    def __init__(self, root: Mapping[str, object]) -> None:
        self._root = root
        self._nodes = 0

    def _tick(self) -> None:
        self._nodes += 1
        if self._nodes > MAX_VALIDATION_NODES:
            raise _LimitExceeded

    def validate(
        self,
        value: object,
        schema: object,
        path: str,
        *,
        depth: int,
        ref_depth: int,
        errors: list[str],
    ) -> None:
        self._tick()
        if depth > MAX_INSTANCE_DEPTH or ref_depth > MAX_REF_DEPTH:
            # Stop walking instead of rejecting the data for a limit.
            return
        if len(errors) >= MAX_VALIDATION_ERRORS:
            return
        if isinstance(schema, bool):
            if not schema:
                errors.append(f"{path}: not allowed")
            return
        if not isinstance(schema, Mapping):
            return
        node = cast(Mapping[str, object], schema)
        if "$ref" in node:
            ref = node["$ref"]
            if isinstance(ref, str):
                try:
                    target = _resolve_pointer(self._root, ref)
                except SchemaError:
                    target = None
                if target is not None:
                    self.validate(
                        value,
                        target,
                        path,
                        depth=depth,
                        ref_depth=ref_depth + 1,
                        errors=errors,
                    )
        if "type" in node:
            expected = node["type"]
            expected_types = [expected] if isinstance(expected, str) else expected
            if isinstance(expected_types, list):
                known = [
                    item
                    for item in expected_types
                    if isinstance(item, str) and item in _TYPES
                ]
                if known and not any(
                    _type_matches(value, item) for item in known
                ):
                    errors.append(f"{path}: type mismatch")
                    return
        if "enum" in node:
            values = node["enum"]
            if isinstance(values, list) and not any(
                _json_equal(value, item) for item in values
            ):
                errors.append(f"{path}: not in enum")
        if "const" in node and not _json_equal(value, node["const"]):
            errors.append(f"{path}: const mismatch")
        for keyword in ("allOf",):
            branches = node.get(keyword)
            if isinstance(branches, list):
                for branch in branches:
                    self.validate(
                        value,
                        branch,
                        path,
                        depth=depth,
                        ref_depth=ref_depth,
                        errors=errors,
                    )
        any_of = node.get("anyOf")
        if isinstance(any_of, list) and not self._any_branch(
            value, any_of, path, depth, ref_depth
        ):
            errors.append(f"{path}: anyOf mismatch")
        one_of = node.get("oneOf")
        if isinstance(one_of, list):
            matched = sum(
                1
                for branch in one_of
                if self._branch_matches(value, branch, path, depth, ref_depth)
            )
            if matched != 1:
                errors.append(f"{path}: oneOf mismatch")
        if "not" in node and self._branch_matches(
            value, node["not"], path, depth, ref_depth
        ):
            errors.append(f"{path}: not mismatch")
        if isinstance(value, str):
            self._validate_string(value, node, path, errors)
        elif _is_number(value):
            self._validate_number(value, node, path, errors)
        elif isinstance(value, list):
            self._validate_array(value, node, path, depth, ref_depth, errors)
        elif isinstance(value, Mapping):
            self._validate_object(value, node, path, depth, ref_depth, errors)
        elif isinstance(value, bool) or value is None:
            pass
        else:
            errors.append(f"{path}: not a JSON value")

    def _branch_matches(
        self,
        value: object,
        branch: object,
        path: str,
        depth: int,
        ref_depth: int,
    ) -> bool:
        branch_errors: list[str] = []
        self.validate(
            value,
            branch,
            path,
            depth=depth,
            ref_depth=ref_depth,
            errors=branch_errors,
        )
        return not branch_errors

    def _any_branch(
        self,
        value: object,
        branches: list[object],
        path: str,
        depth: int,
        ref_depth: int,
    ) -> bool:
        return any(
            self._branch_matches(value, branch, path, depth, ref_depth)
            for branch in branches
        )

    @staticmethod
    def _validate_string(
        value: str, node: Mapping[str, object], path: str, errors: list[str]
    ) -> None:
        minimum = node.get("minLength")
        if isinstance(minimum, int) and len(value) < minimum:
            errors.append(f"{path}: shorter than minLength")
        maximum = node.get("maxLength")
        if isinstance(maximum, int) and len(value) > maximum:
            errors.append(f"{path}: longer than maxLength")
        pattern = node.get("pattern")
        if isinstance(pattern, str):
            try:
                compiled = _compile_pattern(pattern)
            except re.error:
                return
            if compiled.search(value) is None:
                errors.append(f"{path}: pattern mismatch")

    @staticmethod
    def _validate_number(
        value: float, node: Mapping[str, object], path: str, errors: list[str]
    ) -> None:
        minimum = node.get("minimum")
        if _is_number(minimum) and value < minimum:
            errors.append(f"{path}: below minimum")
        maximum = node.get("maximum")
        if _is_number(maximum) and value > maximum:
            errors.append(f"{path}: above maximum")
        exclusive_minimum = node.get("exclusiveMinimum")
        if _is_number(exclusive_minimum) and value <= exclusive_minimum:
            errors.append(f"{path}: not above exclusiveMinimum")
        exclusive_maximum = node.get("exclusiveMaximum")
        if _is_number(exclusive_maximum) and value >= exclusive_maximum:
            errors.append(f"{path}: not below exclusiveMaximum")
        multiple = node.get("multipleOf")
        if _is_number(multiple) and multiple > 0:
            quotient = value / multiple
            if not math.isclose(quotient, round(quotient), rel_tol=1e-9, abs_tol=1e-9):
                errors.append(f"{path}: not a multipleOf value")

    def _validate_array(
        self,
        value: list[object],
        node: Mapping[str, object],
        path: str,
        depth: int,
        ref_depth: int,
        errors: list[str],
    ) -> None:
        minimum = node.get("minItems")
        if isinstance(minimum, int) and len(value) < minimum:
            errors.append(f"{path}: fewer than minItems")
        maximum = node.get("maxItems")
        if isinstance(maximum, int) and len(value) > maximum:
            errors.append(f"{path}: more than maxItems")
        if node.get("uniqueItems") is True:
            seen: set[str] = set()
            for item in value:
                try:
                    encoded = json.dumps(
                        item,
                        sort_keys=True,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        allow_nan=False,
                    )
                except (TypeError, ValueError):
                    errors.append(f"{path}: not a JSON value")
                    return
                if encoded in seen:
                    errors.append(f"{path}: duplicate items")
                    break
                seen.add(encoded)
        prefix = node.get("prefixItems")
        prefix_items = prefix if isinstance(prefix, list) else []
        items = node.get("items")
        for index, item in enumerate(value):
            if index < len(prefix_items):
                self.validate(
                    item,
                    prefix_items[index],
                    f"{path}[{index}]",
                    depth=depth + 1,
                    ref_depth=ref_depth,
                    errors=errors,
                )
            elif items is not None:
                self.validate(
                    item,
                    items,
                    f"{path}[{index}]",
                    depth=depth + 1,
                    ref_depth=ref_depth,
                    errors=errors,
                )

    def _validate_object(
        self,
        value: Mapping[str, object],
        node: Mapping[str, object],
        path: str,
        depth: int,
        ref_depth: int,
        errors: list[str],
    ) -> None:
        minimum = node.get("minProperties")
        if isinstance(minimum, int) and len(value) < minimum:
            errors.append(f"{path}: fewer than minProperties")
        maximum = node.get("maxProperties")
        if isinstance(maximum, int) and len(value) > maximum:
            errors.append(f"{path}: more than maxProperties")
        properties = node.get("properties")
        props = cast(Mapping[str, object], properties) if isinstance(properties, Mapping) else {}
        required = node.get("required")
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in value:
                    errors.append(f"{path}.{key}: required")
        additional = node.get("additionalProperties", True)
        for key, item in value.items():
            if not isinstance(key, str):
                errors.append(f"{path}: non-string key")
                continue
            child_path = f"{path}.{key}"
            if key in props:
                self.validate(
                    item,
                    props[key],
                    child_path,
                    depth=depth + 1,
                    ref_depth=ref_depth,
                    errors=errors,
                )
            elif additional is False:
                errors.append(f"{child_path}: additional property not allowed")
            elif isinstance(additional, Mapping):
                self.validate(
                    item,
                    additional,
                    child_path,
                    depth=depth + 1,
                    ref_depth=ref_depth,
                    errors=errors,
                )


def _json_equal(left: object, right: object) -> bool:
    try:
        return json.dumps(
            left,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ) == json.dumps(
            right,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return False


def validate_instance(instance: object, schema: Mapping[str, object]) -> None:
    """Validate one JSON instance against the parts of a tool schema we know."""
    errors: list[str] = []
    try:
        _InstanceValidator(schema).validate(
            instance,
            schema,
            "$",
            depth=0,
            ref_depth=0,
            errors=errors,
        )
    except _LimitExceeded:
        return
    if errors:
        raise InstanceValidationError(tuple(errors[:MAX_VALIDATION_ERRORS]))


__all__ = [
    "MAX_INSTANCE_DEPTH",
    "MAX_SCHEMA_BYTES",
    "MAX_VALIDATION_ERRORS",
    "InstanceValidationError",
    "SchemaError",
    "accept_tool_schema",
    "schema_fingerprint",
    "validate_instance",
]
