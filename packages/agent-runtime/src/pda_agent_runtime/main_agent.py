from collections.abc import AsyncGenerator
from importlib.resources import files
from typing import Literal
from uuid import UUID

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_providers.llm import LLMEvent, LLMMessage, LLMRequest


class MainAgent:
    def __init__(self, gateway: LLMGateway, model: str) -> None:
        self.gateway = gateway
        self._model = model
        self._core = (
            files("pda_agent_runtime.persona")
            .joinpath("main-v1.md")
            .read_text(encoding="utf-8")
        )

    def stream(
        self,
        request_id: UUID,
        core_version: int,
        tone: str,
        history: list[tuple[Literal["user", "assistant"], str]],
    ) -> AsyncGenerator[LLMEvent]:
        if core_version != 1:
            raise ValueError("Unsupported Main core version")
        return self.gateway.stream(
            LLMRequest(
                request_id,
                self._model,
                (
                    LLMMessage("system", self._core),
                    LLMMessage("system", f"Owner-configured speaking style: {tone}"),
                    *(LLMMessage(role, text) for role, text in history),
                ),
            )
        )
