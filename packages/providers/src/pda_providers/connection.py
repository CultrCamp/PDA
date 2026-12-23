"""Shared server-side connection and request settings for provider adapters."""

import math
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProviderConnectionConfig:
    base_url: str
    timeout_seconds: float = 60.0
    connect_timeout_seconds: float = 10.0
    include_stream_usage: bool = True
    supports_streaming: bool = True

    def __post_init__(self) -> None:
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")
        if (
            not math.isfinite(self.connect_timeout_seconds)
            or self.connect_timeout_seconds <= 0
        ):
            raise ValueError("connect_timeout_seconds must be finite and positive")
