"""Share queue capacity across adapters for a registered provider source."""

import asyncio
from threading import Lock
from uuid import UUID
from weakref import WeakKeyDictionary, WeakValueDictionary

from pda_request_queue import RequestQueue

_queues_by_loop: WeakKeyDictionary[
    asyncio.AbstractEventLoop, WeakValueDictionary[UUID, RequestQueue]
] = WeakKeyDictionary()
_registry_lock = Lock()


def request_queue_for_source(provider_id: UUID) -> RequestQueue:
    """Reuse a source queue while at least one adapter or request holds it."""
    loop = asyncio.get_running_loop()
    with _registry_lock:
        queues = _queues_by_loop.get(loop)
        if queues is None:
            queues = WeakValueDictionary()
            _queues_by_loop[loop] = queues
        queue = queues.get(provider_id)
        if queue is None:
            queue = RequestQueue()
            queues[provider_id] = queue
        return queue
