"""Service for filling character fields through the neutral LLM context."""

from contextlib import aclosing
from pathlib import Path
from uuid import UUID, uuid4

import httpx2

from pda_agent_runtime.character_card import (
    MAX_FILL_RESPONSE_LENGTH,
    CharacterCardFill,
    CharacterCardFillError,
    build_character_card_fill_request,
    parse_character_card_fill,
)
from pda_agent_runtime.llm_gateway import LLMGatewayBusy
from pda_agent_runtime.provider_router import LLMQuotaExceeded
from pda_persistence.providers import ProviderRepository
from pda_providers.llm import (
    LLMCompleted,
    LLMProviderError,
    LLMTextDelta,
    classify_llm_error,
)
from pda_worker.runtime import build_router_from_provider_store


class CharacterCardServiceError(Exception):
    """A character-card fill failed with a user-visible HTTP error."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class CharacterCardService:
    """Invoke the registered LLM with only a neutral system prompt and the card."""

    def __init__(
        self,
        provider_store: ProviderRepository,
        *,
        slot_root: Path,
        transport: httpx2.AsyncBaseTransport | None = None,
        connect_timeout_seconds: float = 10.0,
        include_stream_usage: bool = True,
    ) -> None:
        self._provider_store = provider_store
        self._slot_root = slot_root
        self._transport = transport
        self._connect_timeout_seconds = connect_timeout_seconds
        self._include_stream_usage = include_stream_usage

    async def fill(
        self,
        owner_id: UUID,
        character_card: str,
        *,
        request_id: UUID | None = None,
    ) -> CharacterCardFill:
        try:
            router = await build_router_from_provider_store(
                self._provider_store,
                owner_id,
                slot_root=self._slot_root,
                transport=self._transport,
                initialize_missing_slots=True,
                connect_timeout_seconds=self._connect_timeout_seconds,
                include_stream_usage=self._include_stream_usage,
            )
        except ValueError as exc:
            raise CharacterCardServiceError(
                409,
                "provider_unconfigured",
                "채울 모델로 사용할 등록 LLM Provider가 없습니다.",
            ) from exc

        request = build_character_card_fill_request(
            request_id or uuid4(), router.primary.model, character_card
        )
        chunks: list[str] = []
        received_length = 0
        completed = False
        try:
            async with aclosing(router.stream(request)) as stream:
                async for event in stream:
                    if isinstance(event, LLMTextDelta):
                        received_length += len(event.text)
                        if received_length > MAX_FILL_RESPONSE_LENGTH:
                            raise CharacterCardFillError(
                                "Model response exceeds the fill length limit"
                            )
                        chunks.append(event.text)
                    elif isinstance(event, LLMCompleted):
                        completed = True
        except CharacterCardFillError as exc:
            raise CharacterCardServiceError(
                502,
                "invalid_model_output",
                "모델 응답을 성격 말투와 말하기 스타일로 해석하지 못했습니다.",
            ) from exc
        except LLMGatewayBusy as exc:
            raise CharacterCardServiceError(
                409,
                "provider_busy",
                "다른 LLM 요청을 처리 중입니다. 잠시 후 다시 시도해 주세요.",
            ) from exc
        except LLMQuotaExceeded as exc:
            raise CharacterCardServiceError(
                429,
                "quota_exceeded",
                "LLM 사용 한도에 도달해 채우지 못했습니다.",
            ) from exc
        except LLMProviderError as exc:
            _, code = classify_llm_error(exc)
            raise CharacterCardServiceError(
                503,
                code,
                "중립 모델 호출에 실패해 채우지 못했습니다.",
            ) from exc

        if not completed:
            raise CharacterCardServiceError(
                502,
                "invalid_model_output",
                "모델 응답을 성격 말투와 말하기 스타일로 해석하지 못했습니다.",
            )
        try:
            return parse_character_card_fill("".join(chunks))
        except CharacterCardFillError as exc:
            raise CharacterCardServiceError(
                502,
                "invalid_model_output",
                "모델 응답을 성격 말투와 말하기 스타일로 해석하지 못했습니다.",
            ) from exc
