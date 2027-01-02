"""FileStorageProvider contract for persistent blob storage (ADR-041)."""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class FileObjectMeta:
    """Metadata of one stored object; ``modified_at`` is timezone-aware UTC."""

    key: str
    size_bytes: int
    modified_at: datetime | None = None


class FileStorageProvider(Protocol):
    """Single server-wide persistent blob store storing bytes only."""

    @property
    def adapter_type(self) -> str: ...

    @property
    def fingerprint(self) -> str: ...

    async def write(self, key: str, data: bytes) -> None: ...

    async def write_stream(self, key: str, chunks: AsyncIterable[bytes]) -> None: ...

    def read_stream(self, key: str) -> AsyncIterator[bytes]: ...

    async def read_bytes(self, key: str, *, max_bytes: int) -> bytes: ...

    async def delete(self, key: str) -> None: ...

    async def stat(self, key: str) -> FileObjectMeta: ...

    async def probe(self) -> None: ...

    async def aclose(self) -> None: ...
