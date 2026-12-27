"""Deterministic size limits for captured model request payloads."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from pda_providers.capture import CaptureComponent, CaptureTruncationReason

DEFAULT_CAPTURE_STEP_MAX_BYTES = 262_144
DEFAULT_CAPTURE_TOTAL_MAX_BYTES = 52_428_800
MIN_CAPTURE_MAX_BYTES = 64
MAX_CAPTURE_MAX_BYTES = 2_147_483_647
TRUNCATION_REASON_STEP_SIZE_LIMIT = "step_size_limit"


@dataclass(frozen=True, slots=True)
class PreparedCapturePayload:
    encoded_json: str
    truncated: bool
    truncation_reason: CaptureTruncationReason | None
    stored_bytes: int


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _utf8_size(text: str) -> int:
    return len(text.encode("utf-8"))


def _water_fill(sizes: Sequence[int], budget: int) -> list[int]:
    """Allocate a byte budget max-min fairly across components."""
    count = len(sizes)
    if count == 0:
        return []
    if budget <= 0:
        return [0] * count
    if sum(sizes) <= budget:
        return list(sizes)
    order = sorted(range(count), key=lambda index: sizes[index])
    allocations = [0] * count
    remaining = budget
    level = 0
    remaining_count = count
    for position, index in enumerate(order):
        size = sizes[index]
        cost = (size - level) * remaining_count
        if remaining >= cost:
            remaining -= cost
            level = size
            allocations[index] = size
            remaining_count -= 1
            continue
        base, extra = divmod(remaining, remaining_count)
        for later in order[position:]:
            allocations[later] = level + base + (1 if extra > 0 else 0)
            if extra > 0:
                extra -= 1
        break
    return allocations


def _truncate_string(body: str, max_json_bytes: int) -> str:
    if max_json_bytes < 2:
        return ""
    low = 0
    high = len(body)
    best = 0
    while low <= high:
        middle = (low + high) // 2
        size = _utf8_size(canonical_json(body[:middle]))
        if size <= max_json_bytes:
            best = middle
            low = middle + 1
        else:
            high = middle - 1
    return body[:best]


def _collect_string_leaves(value: object) -> list[str]:
    leaves: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, str):
            leaves.append(node)
        elif isinstance(node, dict):
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    return leaves


def _replace_string_leaves(value: object, replacements: Iterator[str]) -> object:
    if isinstance(value, str):
        return next(replacements)
    if isinstance(value, dict):
        return {
            key: _replace_string_leaves(item, replacements)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_replace_string_leaves(item, replacements) for item in value]
    return value


def truncate_body(body: object, max_json_bytes: int) -> object:
    """Return a JSON-compatible body whose canonical JSON fits the byte budget."""
    if isinstance(body, str):
        return _truncate_string(body, max_json_bytes)
    if isinstance(body, (dict, list)):
        serialized = canonical_json(body)
        if _utf8_size(serialized) <= max_json_bytes:
            return body
        leaves = _collect_string_leaves(body)
        empty_structure = _replace_string_leaves(body, iter([""] * len(leaves)))
        structure_size = _utf8_size(canonical_json(empty_structure))
        if structure_size > max_json_bytes:
            return _truncate_string(serialized, max_json_bytes)
        overhead = structure_size - 2 * len(leaves)
        leaf_budget = max_json_bytes - overhead
        leaf_sizes = [_utf8_size(canonical_json(leaf)) for leaf in leaves]
        allocations = _water_fill(leaf_sizes, leaf_budget)
        truncated_leaves = [
            leaf if size <= allocation else _truncate_string(leaf, allocation)
            for leaf, size, allocation in zip(
                leaves, leaf_sizes, allocations, strict=True
            )
        ]
        rebuilt = _replace_string_leaves(body, iter(truncated_leaves))
        if _utf8_size(canonical_json(rebuilt)) <= max_json_bytes:
            return rebuilt
        return _truncate_string(serialized, max_json_bytes)
    if _utf8_size(canonical_json(body)) <= max_json_bytes:
        return body
    return ""


def _component_payload(
    component: CaptureComponent, *, body: object, truncated: bool
) -> dict[str, object]:
    return {
        "location": component.location,
        "kind": component.kind,
        "chars": component.chars,
        "tokens": component.tokens,
        "token_measured": component.token_measured,
        "token_offset": component.token_offset,
        "ref": component.ref,
        "body": body,
        "truncated": truncated,
    }


def _encode_payload(
    components: Sequence[CaptureComponent],
    bodies: Sequence[object],
    truncated_flags: Sequence[bool],
) -> str:
    payload = {
        "schema_version": 1,
        "components": [
            _component_payload(
                component,
                body=body,
                truncated=truncated,
            )
            for component, body, truncated in zip(
                components, bodies, truncated_flags, strict=True
            )
        ],
    }
    return canonical_json(payload)


def _prefix_fallback(
    components: Sequence[CaptureComponent], step_max_bytes: int
) -> str:
    kept: list[dict[str, object]] = []
    encoded = canonical_json({"schema_version": 1, "components": kept})
    for component in components:
        candidate = [
            *kept,
            _component_payload(component, body="", truncated=True),
        ]
        candidate_encoded = canonical_json(
            {"schema_version": 1, "components": candidate}
        )
        if _utf8_size(candidate_encoded) > step_max_bytes:
            break
        kept = candidate
        encoded = candidate_encoded
    return encoded


def prepare_capture_payload(
    components: Sequence[CaptureComponent],
    *,
    step_max_bytes: int,
) -> PreparedCapturePayload:
    component_list = list(components)
    original_bodies = [component.body for component in component_list]
    encoded = _encode_payload(
        component_list,
        original_bodies,
        [False] * len(component_list),
    )
    size = _utf8_size(encoded)
    if size <= step_max_bytes:
        return PreparedCapturePayload(encoded, False, None, size)

    baseline_bodies = [""] * len(component_list)
    baseline_flags = [True] * len(component_list)
    baseline_encoded = _encode_payload(
        component_list,
        baseline_bodies,
        baseline_flags,
    )
    baseline_size = _utf8_size(baseline_encoded)
    if baseline_size > step_max_bytes:
        fallback = _prefix_fallback(component_list, step_max_bytes)
        return PreparedCapturePayload(
            fallback,
            True,
            TRUNCATION_REASON_STEP_SIZE_LIMIT,
            _utf8_size(fallback),
        )

    overhead = baseline_size - 2 * len(component_list)
    body_budget = step_max_bytes - overhead
    body_sizes = [_utf8_size(canonical_json(body)) for body in original_bodies]
    for _ in range(len(component_list) + 1):
        allocations = _water_fill(body_sizes, body_budget)
        truncated_bodies: list[object] = []
        truncated_flags: list[bool] = []
        for body, body_size, allocation in zip(
            original_bodies, body_sizes, allocations, strict=True
        ):
            if body_size > allocation:
                truncated_bodies.append(truncate_body(body, allocation))
                truncated_flags.append(True)
            else:
                truncated_bodies.append(body)
                truncated_flags.append(False)
        encoded = _encode_payload(
            component_list,
            truncated_bodies,
            truncated_flags,
        )
        encoded_size = _utf8_size(encoded)
        if encoded_size <= step_max_bytes:
            break
        body_budget -= encoded_size - step_max_bytes
        if body_budget < 0:
            encoded = _prefix_fallback(component_list, step_max_bytes)
            break
    else:
        encoded = _prefix_fallback(component_list, step_max_bytes)
    return PreparedCapturePayload(
        encoded,
        True,
        TRUNCATION_REASON_STEP_SIZE_LIMIT,
        _utf8_size(encoded),
    )
