"""In-process decision adapter metrics (ADR-022, NFR-03)."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class _Counter:
    name: str
    help: str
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
        self._requests_total = _Counter(
            "decision_adapter_requests_total", "Total decision adapter requests"
        )
        self._latency_ms = _Counter(
            "decision_adapter_latency_ms", "Decision adapter latency in ms"
        )
        self._circuit_state = _Counter(
            "decision_adapter_circuit_state", "Decision adapter circuit state"
        )
        self._fallback_total = _Counter(
            "decision_adapter_fallback_total", "Decision adapter fallback occurrences"
        )
        self._queue_depth = _Counter(
            "decision_adapter_queue_depth", "Decision adapter queue depth"
        )
        self._queue_rejected_total = _Counter(
            "decision_adapter_queue_rejected_total",
            "Decision adapter rejected queue requests",
        )
        self._inflight_slots = _Counter(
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
        self._requests_total.inc(labels)
        self._latency_ms.set(labels, latency_ms)

    def record_circuit_state(self, provider_id: str, state: str) -> None:
        self._circuit_state.set({"provider_id": provider_id}, _state_value(state))

    def record_fallback(self, provider_id: str, strategy: str) -> None:
        self._fallback_total.inc({"provider_id": provider_id, "strategy": strategy})

    def record_queue(
        self,
        provider_id: str,
        *,
        depth: int,
        inflight: int,
        rejected: bool = False,
    ) -> None:
        self._queue_depth.set({"provider_id": provider_id}, depth)
        self._inflight_slots.set({"provider_id": provider_id}, inflight)
        if rejected:
            self._queue_rejected_total.inc({"provider_id": provider_id})

    def render(self) -> str:
        """Render metrics in Prometheus text exposition format."""
        lines: list[str] = []
        for counter in (
            self._requests_total,
            self._latency_ms,
            self._circuit_state,
            self._fallback_total,
            self._queue_depth,
            self._queue_rejected_total,
            self._inflight_slots,
        ):
            lines.append(f"# HELP {counter.name} {counter.help}")
            lines.append(f"# TYPE {counter.name} gauge")
            for key, value in sorted(counter.values.items()):
                label_str = ",".join(f'{k}="{v}"' for k, v in key)
                lines.append(f"{counter.name}{{{label_str}}} {value}")
        return "\n".join(lines) + "\n"

    def snapshot(self) -> dict[str, dict[tuple[tuple[str, str], ...], float]]:
        return {
            "decision_adapter_requests_total": dict(self._requests_total.values),
            "decision_adapter_latency_ms": dict(self._latency_ms.values),
            "decision_adapter_circuit_state": dict(self._circuit_state.values),
            "decision_adapter_fallback_total": dict(self._fallback_total.values),
            "decision_adapter_queue_depth": dict(self._queue_depth.values),
            "decision_adapter_queue_rejected_total": dict(
                self._queue_rejected_total.values
            ),
            "decision_adapter_inflight_slots": dict(self._inflight_slots.values),
        }


def _state_value(state: str) -> float:
    return {"closed": 0.0, "half_open": 1.0, "open": 2.0}.get(state, 0.0)
