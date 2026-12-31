"""Bundled MCP catalog distributed with the project (ADR-025)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BundledSpec:
    kind: str
    label: str


BUNDLED_SPECS: tuple[BundledSpec, ...] = (
    BundledSpec(kind="clock", label="시계"),
    BundledSpec(kind="calendar", label="달력"),
    BundledSpec(kind="schedule", label="일정"),
)


__all__ = ["BUNDLED_SPECS", "BundledSpec"]
