"""Share queue capacity across adapters for a registered provider source."""

import asyncio
from threading import Lock
from uuid import UUID
from weakref import WeakKeyDictionary

from pda_request_queue import QueueConfig, RequestQueue


class _SourceQueue:
    def __init__(self, config: QueueConfig, revision: int) -> None:
        self.revision = revision
        self.rejected = 0
        self.queue = RequestQueue(config, on_change=self._record_change)

    def _record_change(self, _depth: int, _inflight: int, rejected: bool) -> None:
        self.rejected += int(rejected)


_queues_by_loop: WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[UUID, _SourceQueue]
] = WeakKeyDictionary()
_registry_lock = Lock()
_default_config = QueueConfig()


def request_queue_for_source(
    provider_id: UUID, config: QueueConfig = _default_config, *, revision: int = 0
) -> RequestQueue:
    """Apply current settings to the existing source queue and keep its waiters."""
    loop = asyncio.get_running_loop()
    with _registry_lock:
        queues = _queues_by_loop.setdefault(loop, {})
        source = queues.get(provider_id)
        if source is None:
            source = _SourceQueue(config, revision)
            queues[provider_id] = source
        elif revision > source.revision:
            source.revision = revision
            if config != source.queue.config:
                source.queue.update_config(config)
        return source.queue


def discard_request_queue(provider_id: UUID) -> None:
    """Stop tracking a deleted source. Its outstanding requests keep their queue."""
    loop = asyncio.get_running_loop()
    with _registry_lock:
        _queues_by_loop.get(loop, {}).pop(provider_id, None)


def render_request_queue_metrics(provider_ids: set[UUID]) -> str:
    """Render only the registered sources visible to the current owner."""
    loop = asyncio.get_running_loop()
    with _registry_lock:
        sources = _queues_by_loop.get(loop, {})
        samples = [
            (
                provider_id,
                source.queue.depth if source else 0,
                source.rejected if source else 0,
                source.queue.inflight if source else 0,
            )
            for provider_id in sorted(provider_ids)
            for source in (sources.get(provider_id),)
        ]
    lines: list[str] = []
    for index, (name, kind, description) in enumerate(
        (
            ("ai_provider_queue_depth", "gauge", "Waiting AI provider requests."),
            (
                "ai_provider_queue_rejected_total",
                "counter",
                "Rejected AI provider requests.",
            ),
            (
                "ai_provider_inflight_slots",
                "gauge",
                "Active AI provider request slots.",
            ),
        ),
        start=1,
    ):
        lines.extend((f"# HELP {name} {description}", f"# TYPE {name} {kind}"))
        for sample in samples:
            lines.append(f'{name}{{provider_id="{sample[0]}"}} {sample[index]}')
    return "\n".join(lines) + "\n"
