"""In-process decision adapter metrics (ADR-022, NFR-03)."""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock


@dataclass(slots=True)
class _Metric:
    name: str
    help: str
    kind: str = "gauge"
    values: dict[tuple[tuple[str, str], ...], float] = field(default_factory=dict)

    def inc(self, labels: dict[str, str], amount: float = 1.0) -> None:
        key = tuple(sorted(labels.items()))
        self.values[key] = self.values.get(key, 0.0) + amount

    def set(self, labels: dict[str, str], value: float) -> None:
        key = tuple(sorted(labels.items()))
        self.values[key] = value


class DecisionMetrics:
    """Collects Prometheus-style metrics for decision adapter calls."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._requests_total = _Metric(
            "decision_adapter_requests_total",
            "Total decision adapter requests",
            "counter",
        )
        self._latency_ms = _Metric(
            "decision_adapter_latency_ms", "Decision adapter latency in ms"
        )
        self._circuit_state = _Metric(
            "decision_adapter_circuit_state", "Decision adapter circuit state"
        )
        self._fallback_total = _Metric(
            "decision_adapter_fallback_total",
            "Decision adapter fallback occurrences",
            "counter",
        )
        self._queue_depth = _Metric(
            "decision_adapter_queue_depth", "Decision adapter queue depth"
        )
        self._queue_rejected_total = _Metric(
            "decision_adapter_queue_rejected_total",
            "Decision adapter rejected queue requests",
            "counter",
        )
        self._inflight_slots = _Metric(
            "decision_adapter_inflight_slots",
            "Decision adapter inflight slot usage",
        )

    def record_request(
        self,
        *,
        provider_id: str,
        model_id: str,
        outcome: str,
        error_code: str = "",
        latency_ms: int = 0,
    ) -> None:
        labels = {
            "provider_id": provider_id,
            "model_id": model_id,
            "outcome": outcome,
            "error_code": error_code,
        }
        with self._lock:
            self._requests_total.inc(labels)
            self._latency_ms.set(labels, latency_ms)

    def record_circuit_state(self, provider_id: str, state: str) -> None:
        with self._lock:
            self._circuit_state.set({"provider_id": provider_id}, _state_value(state))

    def record_fallback(self, provider_id: str, strategy: str) -> None:
        with self._lock:
            self._fallback_total.inc({"provider_id": provider_id, "strategy": strategy})

    def record_queue(
        self,
        provider_id: str,
        *,
        depth: int,
        inflight: int,
        rejected: bool = False,
    ) -> None:
        labels = {"provider_id": provider_id}
        with self._lock:
            self._queue_depth.set(labels, depth)
            self._inflight_slots.set(labels, inflight)
            if rejected:
                self._queue_rejected_total.inc(labels)

    def render(self) -> str:
        """Render metrics in Prometheus text exposition format."""
        lines: list[str] = []
        with self._lock:
            for metric in (
                self._requests_total,
                self._latency_ms,
                self._circuit_state,
                self._fallback_total,
                self._queue_depth,
                self._queue_rejected_total,
                self._inflight_slots,
            ):
                lines.append(f"# HELP {metric.name} {metric.help}")
                lines.append(f"# TYPE {metric.name} {metric.kind}")
                for key, value in sorted(metric.values.items()):
                    label_str = ",".join(f'{k}="{_escape_label(v)}"' for k, v in key)
                    lines.append(f"{metric.name}{{{label_str}}} {value}")
        return "\n".join(lines) + "\n"


def _state_value(state: str) -> float:
    return {"closed": 0.0, "half_open": 1.0, "open": 2.0}.get(state, 0.0)


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


process_decision_metrics = DecisionMetrics()
