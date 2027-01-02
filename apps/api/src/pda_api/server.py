"""Real PostgreSQL + Redis + OpenAI-compatible server runner (YAML or legacy .env)."""

import argparse
import asyncio
import datetime
import ipaddress
import logging
import os
import secrets
import time
import traceback
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.middleware import Middleware

from pda_api.auth import AuthSettings, install_auth
from pda_api.backup import (
    BackupRuntime,
    build_auth_backup_wiring,
    build_backup_runtime,
    build_redis_rebuilder,
)
from pda_api.bootstrap_setup import create_bootstrap_setup_app
from pda_api.character_activation import (
    CharacterActivationService,
    CharacterActivationValidator,
)
from pda_api.character_card import CharacterCardService
from pda_api.emergency import EmergencyRuntime, build_emergency_runtime
from pda_api.frames import FrameAnalysisStore
from pda_api.integrations import seed_bundled_integrations
from pda_api.logging_middleware import (
    RequestLoggingMiddleware,
    isolate_uvicorn_loggers,
)
from pda_api.mail_mcp import resolve_mail_mcp_executable
from pda_api.mail_policy import MailPolicyBridge
from pda_api.main import create_app
from pda_api.provider_service import (
    ProviderAPISettings,
    ProviderService,
    ProviderValidationError,
    apply_install_providers,
)
from pda_api.providers import install_providers
from pda_api.runtime_info import configure_runtime_info
from pda_api.server_locale import ServerLocaleService
from pda_api.server_timezone import ServerTimezoneService
from pda_api.setup import SetupSettings, backfill_setup_completion, install_setup
from pda_api.setup_token import announce_setup_token
from pda_api.source_tools import source_runtime
from pda_api.static_routes import install_pwa_static_routes
from pda_api.tools import install_tools
from pda_api.watchdog_heartbeat import build_watchdog_emitter, run_heartbeat_loop
from pda_emotion import EmotionEngine
from pda_file_storage import (
    FileStorageConfig,
    build_file_storage_provider,
    default_file_storage_config,
)
from pda_logging import (
    ContentCaptureConfig,
    ContentCapturePolicy,
    ContentFileSink,
    LoggingRuntimeConfig,
    OperationalLogRingBuffer,
    configure_logging,
    emit,
    open_content_file_sink,
)
from pda_logging.redaction import classify_exception, sanitize_traceback_text
from pda_mail.client import MailService
from pda_mail.service import MailAccountService
from pda_mail.sidechannel import SidechannelMailDispatcher
from pda_mcp.bundled.seeding import resolve_bundled_command
from pda_mcp.manager import MCPManager
from pda_mcp.model import Integration, IntegrationTool
from pda_mcp.transports import build_transport
from pda_mcp.widgets import WidgetEngine, build_widget_render_tool
from pda_memory import MemoryEngine, PersonalityEngine
from pda_memory.hybrid import HybridSearchEngine
from pda_memory.knowledge import EmbeddingSpace, KnowledgeIndexingService
from pda_notifications.channels.config import (
    ChannelKind,
    MqttChannelConfig,
    NotificationChannelNotConfigured,
    NotificationRouting,
    NotificationsConfig,
    SmtpChannelConfig,
    WebhookChannelConfig,
)
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_notifications.channels.store import NotificationDeliveryStore
from pda_notifications.delivery import NotificationDeliveryOrchestrator
from pda_notifications.proactive import BriefingSource
from pda_notifications.push import PushDispatcher
from pda_notifications.service import NotificationService
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.attachments import (
    backfill_legacy_attachment_blobs,
    reap_pending_delete_blobs,
)
from pda_persistence.auth_store import PostgresNormalizedAuthStore
from pda_persistence.character_speech import PostgresSpeechProfiles
from pda_persistence.character_store import PostgresCharacters
from pda_persistence.chat import ChatUnavailable, Conversation
from pda_persistence.context_capture import (
    CaptureRetentionConfig,
    PostgresContextCapture,
)
from pda_persistence.db import (
    create_engine,
    create_null_pool_engine,
    create_sessionmaker,
)
from pda_persistence.emergency import (
    EmergencyError,
    PostgresReplayTarget,
    SnapshotEntity,
)
from pda_persistence.emotion import PostgresEmotionStore
from pda_persistence.env_config import (
    DEFAULT_ORIGIN,
    ServerEnvConfig,
    build_redis_client,
    ensure_key_ring,
    ensure_vapid_keys,
)
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.i18n import translate_server_message
from pda_persistence.install_config import (
    CONFIG_FILE_ENV,
    InstallConfig,
    InstallConfigError,
    InstallProviderConfig,
    load_install_config_for_boot,
    resolve_config_path,
)
from pda_persistence.integrations import PostgresIntegrationStore
from pda_persistence.jobs import PostgresJobRepository
from pda_persistence.knowledge_store import PostgresKnowledgeStore
from pda_persistence.mail import PostgresMailStore
from pda_persistence.memory import PostgresMemoryStore
from pda_persistence.notifications import (
    PostgresNotificationPolicyStore,
    PostgresNotificationStore,
)
from pda_persistence.outbox import (
    OutboxEvent,
    OutboxPoller,
    PostgresOutboxRepository,
)
from pda_persistence.personality import PostgresPersonalityStore
from pda_persistence.postgres import Claim
from pda_persistence.proactive import (
    PostgresProactiveDeliveryStore,
    PostgresProactivePolicyStore,
    PostgresRecentActivityReader,
)
from pda_persistence.providers import (
    PostgresProviderStore,
    ProviderConflict,
    ProviderNotFound,
    ProviderUnavailable,
)
from pda_persistence.resources import Wakeup
from pda_persistence.retention import PostgresRetentionStore, RetentionService
from pda_persistence.routing import RoutingChat
from pda_persistence.schema import owner
from pda_persistence.server_locale import (
    PostgresServerLocaleStore,
    ServerLocaleResolver,
)
from pda_persistence.server_timezone import (
    PostgresServerTimezoneStore,
    ServerTimezoneResolver,
)
from pda_persistence.setup_state import PostgresSetupStateStore
from pda_persistence.tools import PostgresToolStore
from pda_providers.adapters import AdapterContext, get_adapter
from pda_providers.connection import ProviderConnectionConfig
from pda_providers.embedding import (
    EmbeddingCapabilities,
    EmbeddingProvider,
    EmbeddingProviderError,
    EmbeddingRequest,
    EmbeddingResult,
)
from pda_providers.llm import LLMEndpointBlocked
from pda_providers.request_queues import request_queue_for_source
from pda_scheduler import PriorityJobScheduler
from pda_security.tools import (
    ALLOW,
    IMMUTABLE_DENY,
    Effect,
    Principal,
    ToolAudit,
    ToolDefinition,
    ToolError,
    ToolRegistry,
)
from pda_worker.chat_tools import WIDGET_RESULT_FIELDS
from pda_worker.proactive import (
    BriefingItem,
    BriefingProvider,
    BriefingSourceCollector,
    ProactiveJobPayload,
    ProactiveRuntime,
)
from pda_worker.runtime import DynamicAgentWorker, build_router_from_provider_store
from pda_worker.sources import SourceSchedule, load_schedules, run_source_schedule

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[4]
_OPERATIONAL_LOG_RING_BUFFER = OperationalLogRingBuffer(maxlen=2000)
POLL_INTERVAL_SECONDS = 1.0
_TRANSIENT_REPLAY_FAILURES: frozenset[str] = frozenset(
    {"stabilization_failed", "target_state_unavailable"}
)
_ATTACHMENT_REAP_INTERVAL_SECONDS = 60.0


def build_server_briefing_item(readiness_state: str, locale: str) -> BriefingItem:
    """Build the localized server status briefing item for the active locale."""
    readiness = {
        "ready": translate_server_message("briefing.readiness_ready", locale),
        "blocked": translate_server_message("briefing.readiness_blocked", locale),
        "stale": translate_server_message("briefing.readiness_stale", locale),
        "missing": translate_server_message("briefing.readiness_missing", locale),
    }.get(readiness_state, readiness_state)
    return BriefingItem(
        kind="server",
        title=translate_server_message("briefing.title", locale),
        detail=readiness,
    )


def build_content_capture(
    config: ServerEnvConfig,
) -> tuple[ContentCapturePolicy, ContentFileSink | None]:
    """Build the content-capture policy and isolated sink for production boot.

    The isolated content sink is opened only when at least one content toggle
    (including ``chat_logging``) is enabled. When no toggle is enabled the
    policy is still returned with no sink so callers can pass it uniformly.
    """

    logging_config = config.resolved_logging
    capture_config = ContentCaptureConfig(
        chat_logging=logging_config.chat_logging,
        log_user_messages=logging_config.log_user_messages,
        log_assistant_responses=logging_config.log_assistant_responses,
        log_tool_io=logging_config.log_tool_io,
        tool_io_scope=logging_config.tool_io_scope,
        log_raw_model_jsonc=logging_config.log_raw_model_jsonc,
        log_stream_frames=logging_config.log_stream_frames,
        log_network_metadata=logging_config.log_network_metadata,
        content_file=logging_config.content_file,
        operational_log_file=logging_config.file,
    )
    sink: ContentFileSink | None = None
    content_path = capture_config.resolve_content_file()
    if content_path is not None:
        sink = open_content_file_sink(
            content_path,
            max_bytes=logging_config.max_bytes,
            backup_count=logging_config.backup_count,
            retention_days=logging_config.retention_days,
            operational_emit=emit,
        )
    policy = ContentCapturePolicy(capture_config, sink, operational_emit=emit)
    return policy, sink


# Server-owned specialist tool classes and result allowlists (FR-11/FR-16).
_SERVER_EFFECT_TOOL_CLASSES: dict[Effect, str] = {
    Effect.SERVER_READ: "server_read",
    Effect.KNOWLEDGE_READ: "research_read",
    Effect.WEB_SEARCH: "research_read",
    Effect.WEATHER_READ: "research_read",
    Effect.EMAIL_READ: "secretary_read",
    Effect.CALENDAR_READ: "secretary_read",
    Effect.TASK_READ: "secretary_read",
    Effect.DOCUMENT_READ: "secretary_read",
    Effect.SMART_HOME_READ: "secretary_read",
    Effect.EMAIL_WRITE: "secretary_write",
    Effect.CALENDAR_WRITE: "secretary_write",
    Effect.TASK_WRITE: "secretary_write",
    Effect.TASK_DELETE: "secretary_write",
    Effect.REMINDER_WRITE: "secretary_write",
    Effect.DOCUMENT_WRITE: "secretary_write",
    Effect.SMART_HOME_WRITE: "secretary_write",
    Effect.MESSAGE_SEND: "secretary_write",
    Effect.USER_MCP: "mcp_tool",
}
_SERVER_SAFE_RESULT_FIELDS: frozenset[str] = frozenset(
    {
        "state",
        "status",
        "ok",
        "keep",
        "visible",
        "note",
        "message",
        "content",
        "text",
        "title",
        "name",
        "id",
        "kind",
        "mode",
        "value",
        "data",
        "result",
        "results",
        "items",
        "item",
        "count",
        "total",
        "limit",
        "offset",
        "next_page_token",
        "nextPageToken",
        "page_token",
        "max_tokens",
        "maxTokens",
        "usage_tokens",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "token_type",
        "timestamp",
        "observed_at",
        "summary",
        "answer_summary",
        "source_refs",
        "confidence",
        "conflicts",
        "start",
        "end",
        "timezone",
        "all_day",
        "description",
        "html",
        "url",
        "uri",
        "label",
        "fields",
        "rows",
        "events",
        "tasks",
        "entries",
        "pages",
        "next",
        "previous",
        "truncated",
        "rendered",
        "widget_id",
        "template_hash",
        "version",
        "resource",
        "created",
        "deleted",
        "updated",
        "at",
        "at_utc",
        "repeat",
        "created_at",
        "updated_at",
        "date",
        "weekday",
        "weekday_name",
        "base_date",
        "days",
        "utc",
        "local",
        "offset_seconds",
        "epoch_seconds",
        "messages",
        "contents",
        "role",
        "type",
        "mime_type",
        "omitted",
    }
)
# Mail MCP and productivity mail tools return structured account/message fields
# that the generic safe-field allowlist would otherwise strip. Sensitive keys
# are still removed by ``strip_sensitive_keys`` after allowlist redaction.
_MAIL_SAFE_RESULT_FIELDS: frozenset[str] = _SERVER_SAFE_RESULT_FIELDS | frozenset(
    {
        "accounts",
        "account_id",
        "id",
        "label",
        "mode",
        "enabled",
        "access",
        "read",
        "write",
        "folder",
        "messages",
        "message",
        "uid",
        "uids",
        "subject",
        "sender",
        "to",
        "cc",
        "date",
        "snippet",
        "body_text",
        "attachments",
        "filename",
        "content_type",
        "size",
        "truncated",
        "omitted",
        "untrusted_data",
        "marked_read",
        "message_id",
        "recipients",
        "source",
        "resource",
        "data",
        "text",
    }
)


def server_tool_class(definition: ToolDefinition) -> str | None:
    """Resolve the server-owned tool class for a specialist/Main tool."""
    if definition.effect in IMMUTABLE_DENY:
        return None
    if definition.tool_id == "widget.render":
        return "widget_render"
    return _SERVER_EFFECT_TOOL_CLASSES.get(definition.effect)


def server_result_allowlist(
    definition: ToolDefinition, _tool_class: str | None
) -> frozenset[str] | None:
    """Resolve the server-owned result allowlist; unknown tools fail closed.

    ``None`` means no fixed field-name allowlist: user-registered MCP tools
    define their own result shape, so the result keeps its fields and only
    sensitive keys are stripped (ADR-017). It still travels as untrusted data.
    """
    if definition.effect in IMMUTABLE_DENY or definition.effect not in ALLOW:
        return frozenset()
    if definition.tool_id == "widget.render":
        return WIDGET_RESULT_FIELDS
    if definition.effect is Effect.USER_MCP:
        return None
    if definition.effect in {Effect.EMAIL_READ, Effect.EMAIL_WRITE}:
        return _MAIL_SAFE_RESULT_FIELDS
    return _SERVER_SAFE_RESULT_FIELDS


@dataclass(frozen=True)
class _RegisteredEmbeddingProvider:
    provider_id: UUID
    adapter: EmbeddingProvider

    def capabilities(self) -> EmbeddingCapabilities:
        return replace(self.adapter.capabilities(), provider_id=str(self.provider_id))

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        return await self.adapter.embed(request)


class _AutoProvisionRoutingChat(RoutingChat):
    """Ensure the owner has a default persona/active conversation unless temporary mode is on."""

    async def active(self, owner_id: UUID) -> Conversation:
        if await self.ephemeral.has_active(owner_id):
            return await super().active(owner_id)
        return await self.ensure_owner_conversation(owner_id)


async def _seed_notification_config(
    store: NotificationDeliveryStore,
    owner_id: UUID,
    notifications: object | None,
    *,
    now: datetime.datetime,
) -> None:
    """Seed missing notification channels and default routing from install YAML."""
    if notifications is None:
        return
    kinds: tuple[ChannelKind, ...] = ("smtp", "webhook", "mqtt")
    for kind in kinds:
        seed = getattr(notifications, kind, None)
        if seed is None:
            continue
        try:
            await store.get_channel(owner_id, kind)
            continue
        except NotificationChannelNotConfigured:
            pass
        if kind == "smtp":
            config = SmtpChannelConfig.model_validate(
                seed.model_dump(exclude={"password"}, exclude_none=True)
            )
            secret = getattr(seed, "password", None)
        elif kind == "webhook":
            config = WebhookChannelConfig.model_validate(
                seed.model_dump(exclude={"secret"}, exclude_none=True)
            )
            secret = getattr(seed, "secret", None)
        else:
            config = MqttChannelConfig.model_validate(
                seed.model_dump(exclude={"password"}, exclude_none=True)
            )
            secret = getattr(seed, "password", None)
        await store.save_channel(owner_id, kind, config, now, secret=secret)
    routing = getattr(notifications, "routing", None)
    if (
        routing is not None
        and await store.get_routing(owner_id) == NotificationRouting()
    ):
        await store.set_routing(owner_id, routing, now)


class _DynamicWakeup:
    """Redis wakeup coordinator supporting key prefix and lazy single-owner lookup."""

    def __init__(
        self,
        redis: Redis | None,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        key_prefix: str,
    ) -> None:
        self._redis = redis
        self._sessions = session_factory
        self._key_prefix = key_prefix
        self._owner_id: UUID | None = None

    async def _resolve_owner(self) -> UUID | None:
        if self._owner_id is not None:
            return self._owner_id
        try:
            async with self._sessions() as session:
                owner_id = (
                    await session.execute(select(owner.c.id).limit(1))
                ).scalar_one_or_none()
        except SQLAlchemyError, OSError:
            return None
        if owner_id is not None:
            self._owner_id = owner_id
        return owner_id

    async def reachable(self) -> bool:
        if self._redis is None:
            return False
        try:
            return bool(await self._redis.ping())
        except RedisError, OSError:
            return False

    async def signal(self) -> None:
        if self._redis is None:
            return
        owner_id = await self._resolve_owner()
        if owner_id is None:
            return
        await Wakeup(self._redis, owner_id, key_prefix=self._key_prefix).signal()

    async def wait(self, timeout: float = POLL_INTERVAL_SECONDS) -> None:
        if self._redis is None:
            await asyncio.sleep(timeout)
            return
        owner_id = await self._resolve_owner()
        if owner_id is None:
            await asyncio.sleep(timeout)
            return
        await Wakeup(self._redis, owner_id, key_prefix=self._key_prefix).wait(timeout)


def create_server_app(
    config: ServerEnvConfig,
    *,
    migrations_dir: Path | None = None,
    web_dist_dir: Path | None = None,
    web_models_dir: Path | None = None,
    config_path: Path | None = None,
    boot_providers: tuple[InstallProviderConfig, ...] | None = None,
    boot_file_storage: FileStorageConfig | None = None,
) -> FastAPI:
    migrations_path = migrations_dir or (ROOT / "migrations")
    dist_path = web_dist_dir or (ROOT / "apps/web/dist")
    models_path = web_models_dir or (ROOT / "apps/web/public/models")
    resolved_config_path = config_path or resolve_config_path()
    install_config_path = resolved_config_path.expanduser().resolve()
    bundled_command = resolve_bundled_command()
    mail_mcp_command = resolve_mail_mcp_executable()
    command_allowlist = frozenset(config.mcp_command_allowlist)
    if bundled_command is not None:
        command_allowlist = command_allowlist | {bundled_command}
    if mail_mcp_command is not None:
        command_allowlist = command_allowlist | {mail_mcp_command}

    auth_settings = AuthSettings(
        origin=config.origin,
        mode=config.auth_mode,
        idle_seconds=config.auth_idle_seconds,
        absolute_seconds=config.auth_absolute_seconds,
        challenge_seconds=config.auth_challenge_seconds,
        reauth_seconds=config.auth_reauth_seconds,
        recovery_seconds=config.auth_recovery_seconds,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        server_started = False
        emit(
            "server",
            "server.starting",
            level="info",
            message="",
            outcome="ok",
            fields={},
        )
        frame_analysis = getattr(app.state, "frame_analysis", None)
        if frame_analysis is None:
            frame_analysis = FrameAnalysisStore()
            app.state.frame_analysis = frame_analysis
        chat_cipher = ensure_key_ring(config.chat_keys_ref, config.active_key_version)
        applied = await apply_migrations(
            config.postgres_dsn, migrations_path, cipher=chat_cipher
        )
        logger.info("database_migrations_ready applied=%s", applied)

        provider_cipher = ensure_key_ring(
            config.provider_keys_ref, config.provider_active_key_version
        )
        config.provider_slot_root.mkdir(parents=True, exist_ok=True)

        redis_client = build_redis_client(config)
        engine = create_engine(
            config.postgres_dsn,
            pool_size=8,
            pool_timeout=5.0,
            command_timeout=5.0,
        )
        sessions = create_sessionmaker(engine)
        app.state.audit_sessions = sessions
        content_policy, content_sink = build_content_capture(config)
        app.state.content_policy = content_policy
        app.state.content_sink = content_sink
        emergency_runtime: EmergencyRuntime | None = None
        try:
            timezone_store = PostgresServerTimezoneStore(sessions)
            timezone_resolver = ServerTimezoneResolver(
                timezone_store,
                resolved_config_path,
                fallback_timezone=config.timezone,
            )
            await timezone_resolver.initialize()

            async def reconcile_bundled_timezone(timezone: str) -> None:
                manager = getattr(app.state, "mcp_manager", None)
                bundled_command = getattr(app.state, "bundled_mcp_command", None)
                if manager is None:
                    return
                async with sessions() as session:
                    owner_id = (
                        await session.execute(select(owner.c.id).limit(1))
                    ).scalar_one_or_none()
                if owner_id is None:
                    return
                await seed_bundled_integrations(
                    manager,
                    owner_id,
                    command=bundled_command,
                    schedule_data_dir=config.mcp_schedule_data_dir,
                    timezone=timezone,
                )

            timezone_service = ServerTimezoneService(
                timezone_store,
                timezone_resolver,
                resolved_config_path,
                on_changed=reconcile_bundled_timezone,
            )
            app.state.server_timezone_store = timezone_store
            app.state.server_timezone_resolver = timezone_resolver
            app.state.server_timezone_service = timezone_service
            locale_store = PostgresServerLocaleStore(sessions)
            locale_resolver = ServerLocaleResolver(
                locale_store,
                resolved_config_path,
                fallback_locale=config.locale,
            )
            await locale_resolver.initialize()
            locale_service = ServerLocaleService(
                locale_store, locale_resolver, resolved_config_path
            )
            app.state.server_locale_store = locale_store
            app.state.server_locale_resolver = locale_resolver
            app.state.server_locale_service = locale_service
            setup_state = PostgresSetupStateStore(sessions)
            app.state.setup_state = setup_state
            auth_store = PostgresNormalizedAuthStore(sessions)
            ephemeral_store = EphemeralConversationStore(
                ttl_seconds=config.ephemeral_ttl_seconds
            )
            chat_store = _AutoProvisionRoutingChat(
                sessions,
                chat_cipher,
                ephemeral_store,
                file_storage=app.state.file_storage,
            )
            context_capture_store = PostgresContextCapture(
                sessions,
                chat_cipher,
                CaptureRetentionConfig(
                    default_days=config.capture_retention_default_days,
                    min_days=config.capture_retention_min_days,
                    max_days=config.capture_retention_max_days,
                ),
                step_max_bytes=config.context_capture_step_max_bytes,
                total_max_bytes=config.context_capture_total_max_bytes,
            )
            provider_store = PostgresProviderStore(sessions, provider_cipher)
            repaired = await provider_store.migrate_capability_settings()
            logger.info("provider_capability_config_ready repaired=%s", repaired)
            knowledge_store = PostgresKnowledgeStore(sessions, chat_cipher)

            async def resolve_embedding(
                owner_id: UUID, dimensions: int, space: EmbeddingSpace | None
            ) -> EmbeddingProvider | None:
                try:
                    providers = await provider_store.list_providers(owner_id)
                    for item in sorted(
                        providers,
                        key=lambda item: (
                            not item.is_default,
                            item.fallback_order,
                            item.id,
                        ),
                    ):
                        model = item.capability_models.get("embedding")
                        if not (
                            item.enabled and "embedding" in item.capabilities and model
                        ):
                            continue
                        if space is not None and (
                            space.provider_id,
                            space.model,
                        ) != (str(item.id), model):
                            continue
                        secret = await provider_store.read_secret(owner_id, item.id)
                        connection = ProviderConnectionConfig(
                            base_url=item.endpoint,
                            timeout_seconds=item.timeout_seconds,
                            connect_timeout_seconds=config.llm_connect_timeout_seconds,
                        )
                        adapter = get_adapter(item.adapter_type).create_embedding(
                            AdapterContext(
                                connection,
                                lambda key=secret: key,
                                request_queue=request_queue_for_source(
                                    item.id,
                                    item.queue.to_config(),
                                    revision=item.policy_version,
                                ),
                            ),
                            model,
                            dimensions,
                        )
                        return _RegisteredEmbeddingProvider(item.id, adapter)
                except (
                    EmbeddingProviderError,
                    ProviderNotFound,
                    ProviderUnavailable,
                    ValueError,
                ):
                    return None
                return None

            async def resolve_active_embedding(
                space: EmbeddingSpace,
            ) -> EmbeddingProvider | None:
                return await resolve_embedding(space.owner_id, space.dimensions, space)

            app.state.embedding_provider_resolver = resolve_embedding
            app.state.knowledge_service = KnowledgeIndexingService(
                knowledge_store,
                chat_cipher,
                resolve_provider=resolve_active_embedding,
            )
            app.state.hybrid_search = HybridSearchEngine(
                knowledge_store,
                chat_cipher,
                resolve_provider=resolve_active_embedding,
            )
            tool_store = PostgresToolStore(sessions)
            mail_store = PostgresMailStore(sessions, chat_cipher)
            mail_accounts = MailAccountService(mail_store)
            app.state.mail = mail_store
            app.state.tools.mail_send = MailPolicyBridge(mail_accounts)
            app.state.bundled_mcp_command = bundled_command
            app.state.mail_mcp_command = mail_mcp_command
            integration_store = PostgresIntegrationStore(sessions, chat_cipher)
            mcp_cwd_allowlist = frozenset(config.mcp_cwd_allowlist)

            async def record_widget_audit(audit: ToolAudit) -> None:
                await tool_store.record(audit)

            async def generate_tool_widget(
                integration: Integration, tool: IntegrationTool
            ) -> object:
                if tool.input_schema is None or tool.output_schema is None:
                    return None
                try:
                    router = await build_router_from_provider_store(
                        provider_store,
                        integration.owner_id,
                        slot_root=config.provider_slot_root,
                        connect_timeout_seconds=config.llm_connect_timeout_seconds,
                        include_stream_usage=config.llm_include_stream_usage,
                        initialize_missing_slots=True,
                    )
                except Exception:  # noqa: BLE001 - widget generation is optional.
                    emit(
                        "widget",
                        "widget.template.generator_unavailable",
                        level="warning",
                        message="tool widget generator unavailable",
                        outcome="failed",
                        reason="generator_unavailable",
                        fields={"integration_id": str(integration.id)},
                    )
                    return None
                from pda_agent_runtime.tool_widget import (
                    ToolWidgetCaller,
                    ToolWidgetInput,
                )

                return await ToolWidgetCaller(router)(
                    ToolWidgetInput(
                        tool_name=tool.name,
                        description=tool.description,
                        input_schema=tool.input_schema,
                        output_schema=tool.output_schema,
                    )
                )

            app.state.mcp_manager = MCPManager(
                integration_store,
                command_allowlist=command_allowlist,
                cwd_allowlist=mcp_cwd_allowlist,
                max_concurrency=config.mcp_max_concurrency,
                client_metadata_url=(
                    f"{config.origin.rstrip('/')}/api/v1/integrations/oauth/"
                    "client-metadata"
                ),
                transport_factory=lambda integration, secret: build_transport(
                    integration,
                    command_allowlist=command_allowlist,
                    cwd_allowlist=mcp_cwd_allowlist,
                    secret=secret,
                    timeout=config.mcp_timeout_seconds,
                    max_concurrency=config.mcp_max_concurrency,
                ),
                widget_generator=generate_tool_widget,
                widget_audit=record_widget_audit,
            )
            widget_engine = WidgetEngine(integration_store)
            app.state.widget_engine = widget_engine

            async def resolve_owner() -> UUID:
                async with sessions() as session:
                    owner_id = (
                        await session.execute(select(owner.c.id).limit(1))
                    ).scalar_one_or_none()
                if owner_id is None:
                    raise LookupError("owner_missing")
                return owner_id

            app.state.tools.registry = ToolRegistry(
                [
                    build_widget_render_tool(
                        widget_engine, resolve_owner, resource_id="widget"
                    )
                ]
            )
            vapid_keys = ensure_vapid_keys(config.vapid_keys_ref)

            def current_timezone() -> ZoneInfo:
                return timezone_resolver.zoneinfo

            notification_store = PostgresNotificationStore(sessions, chat_cipher)
            notification_service = NotificationService(
                notification_store, timezone=current_timezone
            )
            notifications_config: NotificationsConfig | None = getattr(
                config, "notifications", None
            )
            network_config = getattr(notifications_config, "network", None)
            extra_allowed_ports = (
                tuple(getattr(network_config, "extra_allowed_ports", ()) or ())
                if network_config is not None
                else ()
            )
            destination_validator = SafeDestinationValidator(
                extra_allowed_ports=extra_allowed_ports
            )
            notification_orchestrator = NotificationDeliveryOrchestrator(
                notification_store,
                service=notification_service,
                validator=destination_validator,
                timezone=current_timezone,
            )
            app.state.notification_store = notification_store
            app.state.notification_channel_store = notification_store
            app.state.notification_destination_validator = destination_validator
            app.state.notification_orchestrator = notification_orchestrator
            app.state.notifications = notification_service
            app.state.sidechannel_mail = SidechannelMailDispatcher(
                mail_accounts, MailService(mail_store), notification_service
            )
            notification_policy_store = PostgresNotificationPolicyStore(sessions)
            app.state.notification_policy_store = notification_policy_store
            app.state.vapid_keys = vapid_keys
            app.state.vapid_subject = config.vapid_subject
            push_dispatcher = PushDispatcher(
                notification_service,
                vapid=vapid_keys,
                subject=config.vapid_subject,
            )
            app.state.push_dispatcher = push_dispatcher
            proactive_policy_store = PostgresProactivePolicyStore(sessions)
            proactive_delivery_store = PostgresProactiveDeliveryStore(sessions)
            recent_activity_reader = PostgresRecentActivityReader(sessions)
            app.state.proactive_policy_store = proactive_policy_store
            app.state.proactive_delivery_store = proactive_delivery_store
            app.state.recent_activity = recent_activity_reader

            async def empty_briefing_source(
                _owner_id: UUID, _payload: ProactiveJobPayload
            ) -> list[BriefingItem]:
                return []

            async def server_briefing_source(
                _owner_id: UUID, _payload: ProactiveJobPayload
            ) -> list[BriefingItem]:
                try:
                    health = await chat_store.worker_health()
                except Exception as exc:  # noqa: BLE001 - briefing stays non-fatal.
                    exception_class, reason = classify_exception(exc)
                    logger.warning(
                        "briefing_server_source_failed exception_class=%s reason=%s",
                        exception_class,
                        reason,
                    )
                    return []
                if health.status is None:
                    return []
                return [
                    build_server_briefing_item(
                        health.readiness_state, locale_resolver.locale
                    )
                ]

            briefing_providers: dict[BriefingSource, BriefingProvider] = {
                "calendar": empty_briefing_source,
                "weather": empty_briefing_source,
                "mail": empty_briefing_source,
                "server": server_briefing_source,
            }
            briefing_collector = BriefingSourceCollector(briefing_providers)
            app.state.briefing_source_collector = briefing_collector
            proactive_runtime = ProactiveRuntime(
                proactive_policy_store,
                notification_policy_store,
                recent_activity_reader,
                proactive_delivery_store,
                notification_service,
                dispatcher=push_dispatcher,
                timezone=current_timezone,
                collector=briefing_collector,
            )
            app.state.proactive_runtime = proactive_runtime
            emotion_engine = EmotionEngine(PostgresEmotionStore(sessions))
            memory_engine = MemoryEngine(PostgresMemoryStore(sessions, chat_cipher))
            personality_engine = PersonalityEngine(
                PostgresPersonalityStore(sessions, chat_store)
            )
            wakeup = _DynamicWakeup(
                redis_client, sessions, key_prefix=config.redis_key_prefix
            )

            app.state.auth.store = auth_store
            app.state.chat = chat_store
            app.state.context_capture = context_capture_store
            app.state.retention = RetentionService(
                PostgresRetentionStore(sessions), chat_store
            )
            app.state.characters = PostgresCharacters(chat_store)
            app.state.speech_profiles = PostgresSpeechProfiles(sessions)
            app.state.character_activation_validator = CharacterActivationValidator(
                models_path=models_path,
                characters=app.state.characters,
                speech_profiles=app.state.speech_profiles,
                providers_store=provider_store,
            )
            app.state.character_activation_service = CharacterActivationService(
                app=app,
                characters=app.state.characters,
                validator=app.state.character_activation_validator,
            )
            app.state.diagnostics = chat_store
            app.state.emotion = emotion_engine
            app.state.memory = memory_engine
            app.state.personality = personality_engine
            app.state.wakeup = wakeup
            app.state.providers_store = provider_store
            app.state.character_card_service = CharacterCardService(
                provider_store,
                slot_root=config.provider_slot_root,
                connect_timeout_seconds=config.llm_connect_timeout_seconds,
                include_stream_usage=config.llm_include_stream_usage,
            )
            app.state.tools.repository = tool_store
            app.state.tools.ttl = config.tool_call_ttl
            app.state.tools.timeout = config.tool_timeout_seconds

            # Issue a one-time setup token only if no owner has been registered yet.
            async with sessions() as session:
                owner_exists = (
                    await session.execute(select(owner.c.id).limit(1))
                ).scalar_one_or_none()
            provider_service = ProviderService(
                provider_store,
                settings=ProviderAPISettings(
                    slot_root=config.provider_slot_root,
                    allow_private_network=config.allow_private_network,
                ),
            )
            if owner_exists is None:
                token = secrets.token_urlsafe(32)
                await app.state.auth.issue_setup_token(token, time.time() + 1800)
                announce_setup_token(token)
                logger.warning("owner_setup_pending token=stdout")
            else:
                if boot_providers:
                    try:
                        applied_providers = await apply_install_providers(
                            provider_service,
                            owner_exists,
                            boot_providers,
                            trace_id=uuid4(),
                        )
                    except (
                        ProviderValidationError,
                        ProviderConflict,
                        LLMEndpointBlocked,
                    ) as exc:
                        logger.error(
                            "install_provider_apply_failed code=%s",
                            getattr(exc, "code", type(exc).__name__),
                        )
                        raise InstallConfigError(
                            "provider_apply_failed",
                            translate_server_message(
                                "providers.install_apply_failed",
                                locale_resolver.locale,
                            ),
                        ) from None
                    logger.info("install_providers_applied count=%s", applied_providers)
                await chat_store.ensure_owner_conversation(owner_exists)
                logger.info("owner_already_registered")
                seed_notifications = getattr(
                    notification_store, "seed_from_config", None
                )
                if callable(seed_notifications):
                    await seed_notifications(
                        owner_exists,
                        notifications_config,
                        datetime.datetime.now(datetime.UTC),
                    )
                else:
                    await _seed_notification_config(
                        notification_store,
                        owner_exists,
                        notifications_config,
                        now=datetime.datetime.now(datetime.UTC),
                    )
                await seed_bundled_integrations(
                    app.state.mcp_manager,
                    owner_exists,
                    command=bundled_command,
                    schedule_data_dir=config.mcp_schedule_data_dir,
                    timezone=timezone_resolver.timezone_name,
                )
                runtime = getattr(app.state, "decision_runtime", None)
                if runtime is not None:
                    try:
                        await runtime.sync(provider_store, owner_exists)
                    except Exception as exc:  # noqa: BLE001 - startup sync is best effort.
                        exception_class, reason = classify_exception(exc)
                        logger.error(
                            "decision_provider_runtime_sync_failed exception_class=%s "
                            "reason=%s traceback=%s",
                            exception_class,
                            reason,
                            sanitize_traceback_text(
                                "".join(traceback.format_exception(exc))
                            ),
                        )
                await backfill_setup_completion(
                    config_path=resolved_config_path,
                    server=config.model_copy(
                        update={
                            "timezone": timezone_resolver.timezone_name,
                            "locale": locale_resolver.locale,
                        }
                    ),
                    state=setup_state,
                    repository=provider_store,
                    owner_id=owner_exists,
                    timezone_service=timezone_service,
                    locale_service=locale_service,
                )

            reconcile_receipts = getattr(
                provider_service, "reconcile_slot_audit_receipts", None
            )
            if callable(reconcile_receipts):
                try:
                    reconcile_summary = await reconcile_receipts()
                    logger.info(
                        "slot_audit_receipts_reconciled reconciled=%s failed=%s skipped=%s",
                        getattr(reconcile_summary, "reconciled", 0),
                        getattr(reconcile_summary, "failed", 0),
                        getattr(reconcile_summary, "skipped", 0),
                    )
                except Exception as exc:  # noqa: BLE001 - startup reconcile is best effort.
                    exception_class, reason = classify_exception(exc)
                    logger.warning(
                        "slot_audit_receipts_reconcile_failed exception_class=%s reason=%s",
                        exception_class,
                        reason,
                    )

            redis_ok = await wakeup.reachable()
            logger.info(
                "dependencies_connected postgres=ok redis=%s",
                "ok" if redis_ok else "unavailable",
            )

            def create_job_scheduler(owner_id: UUID) -> PriorityJobScheduler:
                job_engine = create_null_pool_engine(
                    config.postgres_dsn,
                    timeout=5.0,
                    command_timeout=5.0,
                )
                job_sessions = create_sessionmaker(job_engine)
                job_repository = PostgresJobRepository(
                    job_sessions,
                    owner_id=owner_id,
                    dispose_engine=job_engine,
                )
                scheduler = PriorityJobScheduler(job_repository)
                app.state.job_repository = job_repository
                app.state.job_scheduler = scheduler
                app.state.job_owner_id = owner_id
                return scheduler

            initial_scheduler = (
                create_job_scheduler(owner_exists) if owner_exists is not None else None
            )

            async def frame_context(claim: Claim) -> tuple[str, str] | None:
                if claim.owner_id is None or claim.idempotency_key is None:
                    return None
                return frame_analysis.consume_for_turn(
                    claim.owner_id,
                    claim.turn.conversation_id,
                    claim.idempotency_key,
                )

            worker = DynamicAgentWorker(
                chat_store,
                provider_store,
                slot_root=config.provider_slot_root,
                connect_timeout_seconds=config.llm_connect_timeout_seconds,
                include_stream_usage=config.llm_include_stream_usage,
                chat_logging=config.resolved_logging.chat_logging,
                content_policy=content_policy,
                capture_writer=context_capture_store,
                emotion=emotion_engine,
                memory=memory_engine,
                personality=personality_engine,
                widget_engine=widget_engine,
                tool_service=app.state.tools,
                mcp_manager=app.state.mcp_manager,
                frame_context=frame_context,
                principal_mode=config.auth_mode,
                scheduler=initial_scheduler,
                proactive_runtime=proactive_runtime,
                tool_classes=server_tool_class,
                result_allowlists=server_result_allowlist,
            )

            last_cleanup = 0.0

            async def worker_loop() -> None:
                nonlocal last_cleanup
                while True:
                    try:
                        async with sessions() as session:
                            owner_id = (
                                await session.execute(select(owner.c.id).limit(1))
                            ).scalar_one_or_none()
                        if (
                            owner_id is not None
                            and getattr(app.state, "job_scheduler", None) is None
                        ):
                            try:
                                scheduler = create_job_scheduler(owner_id)
                                worker.set_scheduler(scheduler)
                            except Exception as exc:  # noqa: BLE001 - worker loop stays alive.
                                exception_class, reason = classify_exception(exc)
                                logger.error(
                                    "job_scheduler_init_error exception_class=%s "
                                    "reason=%s traceback=%s",
                                    exception_class,
                                    reason,
                                    sanitize_traceback_text(
                                        "".join(traceback.format_exception(exc))
                                    ),
                                )
                        if owner_id is not None and await worker.tick_owner(owner_id):
                            continue
                        if (
                            owner_id is not None
                            and time.monotonic() - last_cleanup >= 60.0
                        ):
                            last_cleanup = time.monotonic()
                            try:
                                await chat_store.cleanup_expired(
                                    owner_id,
                                    datetime.datetime.now(datetime.UTC),
                                )
                            except Exception as exc:  # noqa: BLE001 - worker loop stays alive.
                                exception_class, reason = classify_exception(exc)
                                logger.error(
                                    "chat_cleanup_error exception_class=%s "
                                    "reason=%s traceback=%s",
                                    exception_class,
                                    reason,
                                    sanitize_traceback_text(
                                        "".join(traceback.format_exception(exc))
                                    ),
                                )
                            try:
                                await context_capture_store.cleanup_expired(
                                    owner_id,
                                    datetime.datetime.now(datetime.UTC),
                                )
                            except Exception as exc:  # noqa: BLE001 - worker loop stays alive.
                                exception_class, reason = classify_exception(exc)
                                logger.error(
                                    "context_capture_cleanup_error exception_class=%s "
                                    "reason=%s traceback=%s",
                                    exception_class,
                                    reason,
                                    sanitize_traceback_text(
                                        "".join(traceback.format_exception(exc))
                                    ),
                                )
                    except ChatUnavailable:
                        logger.warning("chat_worker_storage_unavailable")
                    except Exception as exc:  # noqa: BLE001 - worker loop stays alive.
                        exception_class, reason = classify_exception(exc)
                        logger.error(
                            "chat_worker_tick_error exception_class=%s "
                            "reason=%s traceback=%s",
                            exception_class,
                            reason,
                            sanitize_traceback_text(
                                "".join(traceback.format_exception(exc))
                            ),
                        )
                    await wakeup.wait(POLL_INTERVAL_SECONDS)

            outbox_repository = PostgresOutboxRepository(sessions)
            emergency_dir = config.provider_slot_root.parent / "emergency"
            replay_target = getattr(app.state, "emergency_replay_target", None)
            if replay_target is None:
                async with sessions() as session:
                    emergency_owner_id = (
                        await session.execute(select(owner.c.id).limit(1))
                    ).scalar_one_or_none()
                replay_target = PostgresReplayTarget(
                    config.postgres_dsn,
                    owner_id=emergency_owner_id,
                )
            runtime: EmergencyRuntime | None = None
            try:
                runtime = build_emergency_runtime(
                    emergency_dir / "emergency.sqlite3",
                    emergency_dir / "emergency-keys.json",
                    chat_keys_ref=config.chat_keys_ref,
                    replay_target=replay_target,
                )
            except EmergencyError as exc:
                exception_class, reason = classify_exception(exc)
                logger.warning(
                    "emergency_runtime_unavailable exception_class=%s reason=%s",
                    exception_class,
                    reason,
                )
                app.state.emergency_coordinator = None
            if runtime is not None:
                emergency_runtime = runtime
                app.state.emergency_coordinator = runtime.coordinator
                app.state.emergency_store = runtime.store
                app.state.emergency_projector = runtime.projector
                app.state.emergency_journal = runtime.journal
            backup_runtime: BackupRuntime | None = None
            if emergency_runtime is not None:
                try:
                    backup_loop = asyncio.get_running_loop()
                    auth_manifest_provider, auth_restore_runner = (
                        build_auth_backup_wiring(app.state.auth, loop=backup_loop)
                    )
                    backup_runtime = build_backup_runtime(
                        store=emergency_runtime.store,
                        projector=emergency_runtime.projector,
                        backup_root=emergency_dir.parent / "backups",
                        backup_key_path=(
                            emergency_dir.parent / "backup-keys" / "backup-keys.json"
                        ),
                        postgres_dsn=config.postgres_dsn,
                        chat_keys_ref=config.chat_keys_ref,
                        emergency_keys_ref=emergency_dir / "emergency-keys.json",
                        replay_target=replay_target,
                        redis_rebuilder=build_redis_rebuilder(
                            wakeup.reachable,
                            loop=backup_loop,
                            configured=redis_client is not None,
                        ),
                        auth_manifest_provider=auth_manifest_provider,
                        auth_restore_runner=auth_restore_runner,
                    )
                except (EmergencyError, OSError) as exc:
                    exception_class, reason = classify_exception(exc)
                    logger.warning(
                        "backup_runtime_unavailable exception_class=%s reason=%s",
                        exception_class,
                        reason,
                    )
                    backup_runtime = None
            app.state.backup_runtime = backup_runtime
            registered_handlers = getattr(app.state, "outbox_handlers", None)
            if not isinstance(registered_handlers, dict):
                registered_handlers = {}
                app.state.outbox_handlers = registered_handlers

            snapshot_payloads: dict[tuple[str, str], dict[str, Any]] = {}
            snapshot_payload_limit = 512

            async def emergency_outbox_handler(event: OutboxEvent) -> None:
                if runtime is None or not runtime.projector.mark_from_outbox_event(
                    event
                ):
                    return
                key = (event.entity_type, str(event.entity_id))
                snapshot_payloads.pop(key, None)
                snapshot_payloads[key] = dict(event.payload)
                while len(snapshot_payloads) > snapshot_payload_limit:
                    snapshot_payloads.pop(next(iter(snapshot_payloads)))

            registered_handlers["*"] = emergency_outbox_handler

            async def outbox_loop() -> None:
                owner_id: UUID | None = None
                replay_attempted_sequence: int | None = None
                while True:
                    try:
                        if owner_id is None:
                            async with sessions() as session:
                                owner_id = (
                                    await session.execute(select(owner.c.id).limit(1))
                                ).scalar_one_or_none()
                        if owner_id is not None:
                            handlers = getattr(app.state, "outbox_handlers", None)
                            if not isinstance(handlers, dict):
                                handlers = {}
                            poller = OutboxPoller(outbox_repository, owner_id, handlers)
                            await poller.tick()
                            if runtime is not None:
                                runtime.coordinator.record_pg_result(True)
                                if runtime.coordinator.mode == "recovering":
                                    journal_sequence = (
                                        runtime.coordinator.status().journal_sequence
                                    )
                                    if runtime.replayer is None:
                                        if (
                                            replay_attempted_sequence
                                            != journal_sequence
                                        ):
                                            runtime.coordinator.notify(
                                                "emergency_replay_unavailable",
                                                reason="replay_target_unavailable",
                                            )
                                            replay_attempted_sequence = journal_sequence
                                    elif replay_attempted_sequence != journal_sequence:
                                        report = await asyncio.to_thread(
                                            runtime.replayer.replay
                                        )
                                        if (
                                            report.status == "completed"
                                            or report.failure_reason
                                            not in _TRANSIENT_REPLAY_FAILURES
                                        ):
                                            replay_attempted_sequence = (
                                                report.frozen_sequence
                                            )
                                        app.state.emergency_replay_report = report
                                        runtime.coordinator.record_replay_report(
                                            report,
                                            reason=(
                                                None
                                                if report.status == "completed"
                                                else (
                                                    report.failure_reason
                                                    or "replay_degraded"
                                                )
                                            ),
                                        )
                                else:
                                    replay_attempted_sequence = None
                                if snapshot_payloads:
                                    entities = [
                                        SnapshotEntity(
                                            entity_type=entity_type,
                                            entity_id=entity_id,
                                            payload=payload,
                                        )
                                        for (
                                            entity_type,
                                            entity_id,
                                        ), payload in snapshot_payloads.items()
                                    ]
                                    try:
                                        await asyncio.to_thread(
                                            runtime.projector.rebuild,
                                            entities,
                                        )
                                    except Exception as exc:  # noqa: BLE001 - loop stays alive.
                                        exception_class, reason = classify_exception(
                                            exc
                                        )
                                        logger.warning(
                                            "emergency_snapshot_rebuild_error "
                                            "exception_class=%s reason=%s",
                                            exception_class,
                                            reason,
                                        )
                                    finally:
                                        snapshot_payloads.clear()
                                now_iso = datetime.datetime.now(
                                    datetime.UTC
                                ).isoformat()
                                try:
                                    await asyncio.to_thread(
                                        runtime.store.update_meta,
                                        auth_checked_at=now_iso,
                                        policy_checked_at=now_iso,
                                        settings_checked_at=now_iso,
                                        secret_checked_at=now_iso,
                                        last_sync_at=now_iso,
                                    )
                                except Exception as exc:  # noqa: BLE001 - loop stays alive.
                                    exception_class, reason = classify_exception(exc)
                                    logger.warning(
                                        "emergency_freshness_update_error "
                                        "exception_class=%s reason=%s",
                                        exception_class,
                                        reason,
                                    )
                    except asyncio.CancelledError:
                        raise
                    except (SQLAlchemyError, OSError, TimeoutError) as exc:
                        if isinstance(exc, SQLAlchemyError) and runtime is not None:
                            runtime.coordinator.record_pg_result(False)
                        exception_class, reason = classify_exception(exc)
                        logger.warning(
                            "outbox_poll_error exception_class=%s reason=%s",
                            exception_class,
                            reason,
                        )
                    except Exception as exc:  # noqa: BLE001 - outbox loop stays alive.
                        exception_class, reason = classify_exception(exc)
                        logger.error(
                            "outbox_poll_error exception_class=%s reason=%s",
                            exception_class,
                            reason,
                        )
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)

            async def attachment_reap_loop() -> None:
                while True:
                    try:
                        await reap_pending_delete_blobs(
                            sessions, getattr(app.state, "file_storage", None)
                        )
                    except Exception as exc:  # noqa: BLE001 - reaper stays alive.
                        exception_class, reason = classify_exception(exc)
                        logger.error(
                            "attachment_reap_error exception_class=%s reason=%s "
                            "traceback=%s",
                            exception_class,
                            reason,
                            sanitize_traceback_text(
                                "".join(traceback.format_exception(exc))
                            ),
                        )
                    try:
                        await backfill_legacy_attachment_blobs(
                            sessions, getattr(app.state, "file_storage", None)
                        )
                    except Exception as exc:  # noqa: BLE001 - backfill stays isolated.
                        exception_class, reason = classify_exception(exc)
                        logger.error(
                            "attachment_backfill_error exception_class=%s reason=%s "
                            "traceback=%s",
                            exception_class,
                            reason,
                            sanitize_traceback_text(
                                "".join(traceback.format_exception(exc))
                            ),
                        )
                    await asyncio.sleep(_ATTACHMENT_REAP_INTERVAL_SECONDS)

            async def source_loop(schedule: SourceSchedule) -> None:
                async def scheduled_actor(*, revalidate: bool = False) -> Principal:
                    # The grant comes from server configuration. Recheck the owner
                    # on every claim and dispatch, with no synthetic user session.
                    async with sessions() as session:
                        actor = await session.scalar(select(owner.c.id).limit(1))
                    if actor is None or actor != schedule.binding.owner_id:
                        raise ToolError("principal_changed")
                    return Principal(
                        owner_id=actor,
                        session_id=None,
                        mode=config.auth_mode,
                        authenticated=True,
                        role="scheduler",
                        source="agent",
                    )

                async for receipt in run_source_schedule(
                    app.state.mcp_manager,
                    tool_store,
                    scheduled_actor,
                    schedule,
                    runtime=source_runtime(app, app.state.tools),
                ):
                    logger.info(
                        "mcp_schedule call=%s status=%s",
                        receipt.call_id,
                        receipt.status,
                    )

            schedules = load_schedules(config.mcp_schedules_ref)
            source_tasks = [
                asyncio.create_task(source_loop(item)) for item in schedules
            ]
            worker_task = asyncio.create_task(worker_loop())
            outbox_task = asyncio.create_task(outbox_loop())
            emitter = build_watchdog_emitter(config)
            heartbeat_task: asyncio.Task[None] | None = None
            if emitter is not None and config.watchdog is not None:
                app.state.watchdog_emitter = emitter
                heartbeat_task = asyncio.create_task(
                    run_heartbeat_loop(
                        emitter,
                        interval_seconds=float(
                            config.watchdog.heartbeat_interval_seconds
                        ),
                    )
                )
            reap_task = asyncio.create_task(attachment_reap_loop())
            emit(
                "server",
                "server.started",
                level="info",
                message="",
                outcome="ok",
                fields={},
            )
            server_started = True
            try:
                yield
            finally:
                if server_started:
                    emit(
                        "server",
                        "server.stopping",
                        level="info",
                        message="",
                        outcome="ok",
                        fields={},
                    )
                for task in source_tasks:
                    task.cancel()
                await asyncio.gather(*source_tasks, return_exceptions=True)
                worker_task.cancel()
                with suppress(asyncio.CancelledError):
                    await worker_task
                outbox_task.cancel()
                with suppress(asyncio.CancelledError):
                    await outbox_task
                if heartbeat_task is not None:
                    heartbeat_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await heartbeat_task
                app.state.watchdog_emitter = None
                if emergency_runtime is not None:
                    with suppress(Exception):
                        emergency_runtime.store.close()
                    emergency_runtime = None
                outbox_handlers_state = getattr(app.state, "outbox_handlers", None)
                if isinstance(outbox_handlers_state, dict):
                    outbox_handlers_state.pop("*", None)
                app.state.emergency_coordinator = None
                app.state.emergency_store = None
                app.state.emergency_projector = None
                app.state.emergency_journal = None
                app.state.emergency_replay_report = None
                app.state.backup_runtime = None
                reap_task.cancel()
                with suppress(asyncio.CancelledError):
                    await reap_task
                with suppress(Exception):
                    await worker.aclose()
                with suppress(Exception):
                    frame_analysis.close()
                app.state.frame_analysis = None
                job_scheduler = getattr(app.state, "job_scheduler", None)
                if job_scheduler is not None:
                    with suppress(Exception):
                        await asyncio.to_thread(job_scheduler.close)
                app.state.job_repository = None
                app.state.job_scheduler = None
                app.state.job_owner_id = None
                app.state.auth.store = None
                app.state.chat = None
                app.state.context_capture = None
                app.state.retention = None
                app.state.characters = None
                app.state.speech_profiles = None
                app.state.character_activation_validator = None
                app.state.character_activation_service = None
                app.state.diagnostics = None
                app.state.emotion = None
                app.state.memory = None
                app.state.personality = None
                app.state.wakeup = None
                app.state.providers_store = None
                app.state.character_card_service = None
                app.state.tools.repository = None
                app.state.tools.mail_send = None
                app.state.mail = None
                app.state.mcp_manager = None
                app.state.bundled_mcp_command = None
                app.state.mail_mcp_command = None
                app.state.widget_engine = None
                app.state.notification_store = None
                app.state.notification_channel_store = None
                app.state.notification_orchestrator = None
                app.state.notification_destination_validator = None
                app.state.notifications = None
                app.state.sidechannel_mail = None
                app.state.notification_policy_store = None
                app.state.vapid_keys = None
                app.state.push_dispatcher = None
                app.state.proactive_policy_store = None
                app.state.proactive_delivery_store = None
                app.state.recent_activity = None
                app.state.proactive_runtime = None
                app.state.setup_state = None
                app.state.server_timezone_service = None
                app.state.server_timezone_resolver = None
                app.state.server_timezone_store = None
                app.state.server_locale_service = None
                app.state.server_locale_resolver = None
                app.state.server_locale_store = None
                app.state.content_policy = None
                app.state.content_sink = None
                app.state.audit_sessions = None
                if content_sink is not None:
                    with suppress(Exception):
                        content_sink.close(timeout=2.0)
        finally:
            if emergency_runtime is not None:
                with suppress(Exception):
                    emergency_runtime.store.close()
                app.state.emergency_coordinator = None
                app.state.emergency_store = None
                app.state.emergency_projector = None
                app.state.emergency_journal = None
                app.state.emergency_replay_report = None
            app.state.backup_runtime = None
            file_storage = getattr(app.state, "file_storage", None)
            if file_storage is not None:
                with suppress(Exception):
                    await file_storage.aclose()
            app.state.file_storage = None
            await engine.dispose()
            if redis_client is not None:
                await redis_client.aclose()
            emit(
                "server",
                "server.stopped",
                level="info",
                message="",
                outcome="ok",
                fields={},
            )

    app = create_app(origin=config.origin, lifespan=lifespan, models_path=models_path)
    outbox_handlers: dict[str, Callable[[OutboxEvent], Awaitable[None]]] = {}
    app.state.outbox_handlers = outbox_handlers
    app.state.emergency_replay_report = None
    app.state.install_config_path = install_config_path
    app.state.bundled_mcp_command = bundled_command
    app.state.mail_mcp_command = mail_mcp_command
    app.state.mcp_command_allowlist = command_allowlist
    app.state.operational_log_ring_buffer = _OPERATIONAL_LOG_RING_BUFFER
    app.state.operational_log_file = config.resolved_logging.file
    app.state.file_storage = build_file_storage_provider(
        boot_file_storage or default_file_storage_config()
    )
    # Keep request logging inside the existing request_context middleware so the
    # structured log trace_id matches the X-Trace-Id response/error contract.
    app.user_middleware.append(Middleware(RequestLoggingMiddleware))
    isolate_uvicorn_loggers()
    configure_runtime_info(app, debug=config.debug)
    app.state.models_path = models_path
    auth_service = install_auth(app, auth_settings, store=None)
    install_tools(app, auth_service, store=None)
    install_providers(
        app,
        store=None,
        settings=ProviderAPISettings(
            slot_root=config.provider_slot_root,
            allow_private_network=config.allow_private_network,
        ),
        transport=None,
    )
    install_setup(
        app,
        settings=SetupSettings(config_path=resolved_config_path, server=config),
    )

    install_pwa_static_routes(
        app,
        dist_path=dist_path,
        models_path=models_path,
        public_fallback_dir=ROOT / "apps/web/public",
    )

    return app


def _ensure_localhost_cert(cert_dir: Path) -> tuple[Path, Path]:
    cert_dir.mkdir(parents=True, exist_ok=True)
    key_path, cert_path = cert_dir / "key.pem", cert_dir / "cert.pem"
    if key_path.is_file() and cert_path.is_file():
        return key_path, cert_path
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    os.chmod(key_path, 0o600)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


def _logging_runtime_config(config: ServerEnvConfig) -> LoggingRuntimeConfig:
    """Map install ``server.logging`` configuration onto the pda_logging runtime."""
    logging_config = config.resolved_logging
    level = logging_config.level
    if config.logging is None and config.debug:
        # §4/§6: server.debug selects debug only when no explicit logging level
        # exists. Boot migration records logging.level=debug for legacy configs.
        level = "debug"
    return LoggingRuntimeConfig(
        level=level,
        debug=config.debug,
        component_levels=logging_config.component_levels,
        third_party_levels=logging_config.third_party_levels,
        format=logging_config.format,
        timezone=logging_config.timezone or config.timezone,
        file=logging_config.file,
        max_bytes=logging_config.max_bytes,
        backup_count=logging_config.backup_count,
        max_field_length=logging_config.max_field_length,
        max_line_bytes=logging_config.max_line_bytes,
        sampling=logging_config.sampling,
        extra_sinks=(_OPERATIONAL_LOG_RING_BUFFER,),
    )


def _configure_server_logging(config: ServerEnvConfig) -> None:
    """Install the single pda_logging runtime for the API process."""
    configure_logging(_logging_runtime_config(config))


# Third-party loggers that stay at their default threshold unless explicitly
# raised. Bootstrap mode needs all of them to observe setup/startup failures.
_BOOTSTRAP_THIRD_PARTY_LOGGERS: tuple[str, ...] = ("aiosqlite", "httpx", "uvicorn")


def _bootstrap_logging_runtime_config() -> LoggingRuntimeConfig:
    """Forcibly enable all logging while the server is in first-boot setup.

    ``config.yaml`` does not exist yet, so bootstrap cannot read logging
    settings from it. Trace level, debug, trace-level allowlisted third-party
    loggers, console output and disabled sampling make every setup event
    observable without a file writer.
    """
    return LoggingRuntimeConfig(
        level="trace",
        debug=True,
        third_party_levels={name: "trace" for name in _BOOTSTRAP_THIRD_PARTY_LOGGERS},
        format="console",
        file=None,
        sampling="off",
        extra_sinks=(_OPERATIONAL_LOG_RING_BUFFER,),
    )


def _configure_bootstrap_logging() -> None:
    """Install the forced bootstrap logging runtime until config.yaml exists."""
    configure_logging(_bootstrap_logging_runtime_config())


def _handle_boot_config_error(exc: InstallConfigError, path: Path) -> None:
    """Map a boot loader error to first-boot setup or a clean process exit."""
    if exc.code == "config_missing":
        logger.warning("install_config_missing file=%s setup=required", path.name)
        return
    logger.error(
        "install_config_error code=%s file=%s fields=%s",
        exc.code,
        path.name,
        ",".join(str(item.get("field", "")) for item in exc.fields) or "-",
    )
    raise SystemExit(2) from None


LOCAL_TLS_DIR = ROOT / "deploy/.smoke-secrets/local-tls"
DEFAULT_PORT = 9444


def _listen_address(
    origin: str,
    bind_host: str | None = None,
    port: int = DEFAULT_PORT,
) -> tuple[str, int]:
    parsed = urlsplit(origin)
    if bind_host is not None:
        host = bind_host
    else:
        host = (
            "127.0.0.1" if parsed.hostname in ("localhost", "127.0.0.1") else "0.0.0.0"
        )
    return host, port


def create_server_app_from_config() -> FastAPI:
    """Import-string factory used by uvicorn reload mode."""
    yaml_path = resolve_config_path()
    install: InstallConfig | None
    try:
        install = load_install_config_for_boot(yaml_path)
    except InstallConfigError as exc:
        _handle_boot_config_error(exc, yaml_path)
        install = None
    if install is None:
        _configure_bootstrap_logging()
        bootstrap_app = create_bootstrap_setup_app(config_path=yaml_path)
        bootstrap_app.user_middleware.append(Middleware(RequestLoggingMiddleware))
        return bootstrap_app
    _configure_server_logging(install.server)
    return create_server_app(
        install.server,
        config_path=yaml_path,
        boot_providers=install.providers,
        boot_file_storage=install.file_storage,
    )


def _run_bootstrap_setup(
    yaml_path: Path,
    key_path: Path,
    cert_path: Path,
    bind_host: str | None = None,
    port: int = DEFAULT_PORT,
) -> bool:
    """Serve the first-boot setup app; return True after the install YAML is saved."""
    _configure_bootstrap_logging()
    saved = False
    server_holder: dict[str, uvicorn.Server] = {}

    def on_saved() -> None:
        nonlocal saved
        saved = True
        server = server_holder.get("server")
        if server is not None:
            asyncio.get_running_loop().call_later(
                0.25, setattr, server, "should_exit", True
            )

    app = create_bootstrap_setup_app(
        config_path=yaml_path,
        on_saved=on_saved,
    )
    if isinstance(app, FastAPI):
        app.user_middleware.append(Middleware(RequestLoggingMiddleware))
    host, port = _listen_address(DEFAULT_ORIGIN, bind_host, port)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            ssl_keyfile=str(key_path),
            ssl_certfile=str(cert_path),
            access_log=False,
            log_config=None,
        )
    )
    server_holder["server"] = server
    server.run()
    return saved


def main(argv: list[str] | None = None) -> None:
    configure_logging()
    parser = argparse.ArgumentParser(prog="pda_api.server")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to the install configuration YAML (overrides PDA_CONFIG_FILE)",
    )
    parser.add_argument(
        "--host",
        default=None,
        help=(
            "Bind host (defaults to 127.0.0.1 for localhost origins, otherwise 0.0.0.0)"
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="Bind port (default: 9444)",
    )
    args = parser.parse_args(argv)
    yaml_path = resolve_config_path(args.config)
    bind_host = args.host
    bind_port = args.port
    key_path, cert_path = _ensure_localhost_cert(LOCAL_TLS_DIR)
    while True:
        install: InstallConfig | None
        try:
            install = load_install_config_for_boot(yaml_path)
        except InstallConfigError as exc:
            _handle_boot_config_error(exc, yaml_path)
            install = None
        if install is None:
            if not _run_bootstrap_setup(
                yaml_path, key_path, cert_path, bind_host, bind_port
            ):
                return
            continue
        config = install.server
        debug = config.debug
        host, port = _listen_address(config.origin, bind_host, bind_port)
        if debug:
            # The reloader parent must not open the log file: the spawned
            # factory child owns the file writer. Two processes rotating
            # the same file fails on Windows (WinError 32).
            configure_logging(LoggingRuntimeConfig(level="debug", debug=True))
            os.environ[CONFIG_FILE_ENV] = str(yaml_path)
            uvicorn.run(
                "pda_api.server:create_server_app_from_config",
                factory=True,
                host=host,
                port=port,
                ssl_keyfile=str(key_path),
                ssl_certfile=str(cert_path),
                access_log=True,
                log_level="debug",
                log_config=None,
                reload=True,
                reload_dirs=[
                    str(ROOT / "apps/api/src"),
                    str(ROOT / "apps/worker/src"),
                    str(ROOT / "packages/agent-runtime/src"),
                    str(ROOT / "packages/attachments/src"),
                    str(ROOT / "packages/emotion/src"),
                    str(ROOT / "packages/file-storage/src"),
                    str(ROOT / "packages/memory/src"),
                    str(ROOT / "packages/notifications/src"),
                    str(ROOT / "packages/persistence/src"),
                    str(ROOT / "packages/providers/src"),
                    str(ROOT / "packages/security/src"),
                    str(ROOT / "packages/speech/src"),
                ],
            )
            return
        _configure_server_logging(config)
        app = create_server_app(
            config,
            config_path=yaml_path,
            boot_providers=install.providers,
            boot_file_storage=install.file_storage,
        )
        uvicorn.run(
            app,
            host=host,
            port=port,
            ssl_keyfile=str(key_path),
            ssl_certfile=str(cert_path),
            access_log=False,
            log_config=None,
        )
        return


if __name__ == "__main__":
    main()
