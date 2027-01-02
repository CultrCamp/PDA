"""Bounded-label Prometheus metrics registry (FR-23, NFR-10, #41).

Standard library only, matching the rest of ``pda_logging``.

Low-cardinality contract: label values are reduced to a bounded identifier
alphabet and length; anything else collapses to ``other``. Raw user text, URLs,
tokens, request IDs and trace IDs must never be used as label values. Labels
are rendered sorted so the output is deterministic for scraping and tests.
"""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Mapping

__all__ = [
    "METRICS",
    "CounterHandle",
    "GaugeHandle",
    "MetricsRegistry",
    "SummaryHandle",
    "counter",
    "gauge",
    "metric_names",
    "render_metrics",
    "reset_metrics",
    "safe_label_value",
    "summary",
]

_MAX_LABEL_LENGTH = 64
_SAFE_LABEL = re.compile(r"^[A-Za-z0-9_.:/-]{1,64}$")
_LABEL_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")

type _LabelKey = tuple[tuple[str, str], ...]


def safe_label_value(value: object) -> str:
    """Return a bounded, identifier-safe Prometheus label value.

    Values outside the bounded identifier alphabet (user text, URLs, emails,
    paths with spaces, secrets with punctuation) collapse to ``other`` instead
    of being rewritten, so high-cardinality content can never become a label.
    """

    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "other"
    text = str(value).strip()
    if (
        not text
        or len(text) > _MAX_LABEL_LENGTH
        or not _SAFE_LABEL.fullmatch(text)
    ):
        return "other"
    return text


def _escape_label(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
    )


def _format_value(value: float) -> str:
    if math.isnan(value) or math.isinf(value):
        return "0"
    if float(value).is_integer():
        return str(int(value))
    return repr(float(value))


def _label_key(labels: Mapping[str, object] | None) -> _LabelKey:
    if not labels:
        return ()
    items: list[tuple[str, str]] = []
    for name, value in labels.items():
        if not isinstance(name, str) or not _LABEL_NAME.fullmatch(name):
            raise ValueError(f"invalid metric label name: {name!r}")
        items.append((name, safe_label_value(value)))
    items.sort(key=lambda item: item[0])
    return tuple(items)


def _labels_text(key: _LabelKey) -> str:
    if not key:
        return ""
    rendered = ",".join(
        f'{name}="{_escape_label(value)}"' for name, value in key
    )
    return "{" + rendered + "}"


class _Family:
    def __init__(self, name: str, help_text: str, kind: str) -> None:
        self.name = name
        self.help = help_text
        self.kind = kind
        self.values: dict[_LabelKey, float] = {}
        self.sums: dict[_LabelKey, float] = {}
        self.counts: dict[_LabelKey, int] = {}


class MetricsRegistry:
    """Thread-safe registry for low-cardinality counter/summary/gauge families."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._families: dict[str, _Family] = {}

    def _register(self, name: str, help_text: str, kind: str) -> _Family:
        with self._lock:
            family = self._families.get(name)
            if family is None:
                family = _Family(name, help_text, kind)
                self._families[name] = family
            elif family.kind != kind:
                raise ValueError(
                    f"metric {name!r} already registered as {family.kind}"
                )
            return family

    def counter(self, name: str, help_text: str) -> CounterHandle:
        self._register(name, help_text, "counter")
        return CounterHandle(self, name)

    def summary(self, name: str, help_text: str) -> SummaryHandle:
        self._register(name, help_text, "summary")
        return SummaryHandle(self, name)

    def gauge(self, name: str, help_text: str) -> GaugeHandle:
        self._register(name, help_text, "gauge")
        return GaugeHandle(self, name)

    def inc(
        self,
        name: str,
        labels: Mapping[str, object] | None = None,
        value: float = 1.0,
    ) -> None:
        key = _label_key(labels)
        with self._lock:
            family = self._families.get(name)
            if family is None or family.kind != "counter":
                raise ValueError(f"unknown counter metric: {name!r}")
            family.values[key] = family.values.get(key, 0.0) + float(value)

    def observe(
        self,
        name: str,
        labels: Mapping[str, object] | None = None,
        value: float = 0.0,
    ) -> None:
        key = _label_key(labels)
        with self._lock:
            family = self._families.get(name)
            if family is None or family.kind != "summary":
                raise ValueError(f"unknown summary metric: {name!r}")
            family.sums[key] = family.sums.get(key, 0.0) + float(value)
            family.counts[key] = family.counts.get(key, 0) + 1

    def set(
        self,
        name: str,
        labels: Mapping[str, object] | None = None,
        value: float = 0.0,
    ) -> None:
        key = _label_key(labels)
        with self._lock:
            family = self._families.get(name)
            if family is None or family.kind != "gauge":
                raise ValueError(f"unknown gauge metric: {name!r}")
            family.values[key] = float(value)

    def metric_names(self) -> list[str]:
        with self._lock:
            return sorted(self._families)

    def reset(self) -> None:
        """Clear recorded samples while keeping registered metric families."""

        with self._lock:
            for family in self._families.values():
                family.values.clear()
                family.sums.clear()
                family.counts.clear()

    def render(self) -> str:
        lines: list[str] = []
        with self._lock:
            for name in sorted(self._families):
                family = self._families[name]
                lines.append(f"# HELP {name} {family.help}")
                lines.append(f"# TYPE {name} {family.kind}")
                if family.kind == "summary":
                    for key in sorted(family.sums):
                        labels = _labels_text(key)
                        lines.append(
                            f"{name}_sum{labels} "
                            f"{_format_value(family.sums[key])}"
                        )
                        lines.append(
                            f"{name}_count{labels} {family.counts[key]}"
                        )
                else:
                    for key in sorted(family.values):
                        labels = _labels_text(key)
                        lines.append(
                            f"{name}{labels} {_format_value(family.values[key])}"
                        )
        return "\n".join(lines) + ("\n" if lines else "")


class CounterHandle:
    def __init__(self, registry: MetricsRegistry, name: str) -> None:
        self._registry = registry
        self._name = name

    def inc(
        self,
        labels: Mapping[str, object] | None = None,
        value: float = 1.0,
    ) -> None:
        self._registry.inc(self._name, labels, value)


class SummaryHandle:
    def __init__(self, registry: MetricsRegistry, name: str) -> None:
        self._registry = registry
        self._name = name

    def observe(
        self,
        labels: Mapping[str, object] | None = None,
        value: float = 0.0,
    ) -> None:
        self._registry.observe(self._name, labels, value)


class GaugeHandle:
    def __init__(self, registry: MetricsRegistry, name: str) -> None:
        self._registry = registry
        self._name = name

    def set(
        self,
        labels: Mapping[str, object] | None = None,
        value: float = 0.0,
    ) -> None:
        self._registry.set(self._name, labels, value)


METRICS = MetricsRegistry()


def counter(name: str, help_text: str) -> CounterHandle:
    return METRICS.counter(name, help_text)


def summary(name: str, help_text: str) -> SummaryHandle:
    return METRICS.summary(name, help_text)


def gauge(name: str, help_text: str) -> GaugeHandle:
    return METRICS.gauge(name, help_text)


def render_metrics() -> str:
    return METRICS.render()


def metric_names() -> list[str]:
    return METRICS.metric_names()


def reset_metrics() -> None:
    METRICS.reset()
