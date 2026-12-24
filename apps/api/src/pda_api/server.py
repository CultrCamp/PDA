"""Real PostgreSQL + Redis + OpenAI-compatible server runner (YAML or legacy .env)."""

import argparse
import asyncio
import datetime
import ipaddress
import logging
import os
import secrets
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_api.auth import AuthSettings, install_auth
from pda_api.character_card import CharacterCardService
from pda_api.mail_policy import MailPolicyBridge
from pda_api.main import create_app
from pda_api.provider_service import (
    ProviderAPISettings,
    ProviderService,
    ProviderValidationError,
    apply_install_providers,
)
from pda_api.providers import install_providers
from pda_api.setup import SetupSettings, install_setup
from pda_api.source_tools import source_runtime
from pda_api.tools import install_tools
from pda_emotion import EmotionEngine
from pda_mail.service import MailAccountService
from pda_mcp.manager import MCPManager
from pda_mcp.transports import build_transport
from pda_mcp.widgets import WidgetEngine, build_widget_render_tool
from pda_memory import MemoryEngine, PersonalityEngine
from pda_memory.hybrid import HybridSearchEngine
from pda_memory.knowledge import EmbeddingSpace, KnowledgeIndexingService
from pda_notifications.push import PushDispatcher
from pda_notifications.service import NotificationService
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth import PostgresAuthStore
from pda_persistence.character_store import PostgresCharacters
from pda_persistence.chat import ChatUnavailable, Conversation
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.emotion import PostgresEmotionStore
from pda_persistence.env_config import (
    ServerEnvConfig,
    build_redis_client,
    ensure_key_ring,
    ensure_vapid_keys,
)
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.install_config import (
    CONFIG_FILE_ENV,
    InstallConfig,
    InstallConfigError,
    InstallProviderConfig,
    load_install_config,
    specified_config_path,
)
from pda_persistence.integrations import PostgresIntegrationStore
from pda_persistence.knowledge_store import PostgresKnowledgeStore
from pda_persistence.mail import PostgresMailStore
from pda_persistence.memory import PostgresMemoryStore
from pda_persistence.notifications import (
    PostgresNotificationPolicyStore,
    PostgresNotificationStore,
)
from pda_persistence.personality import PostgresPersonalityStore
from pda_persistence.providers import (
    PostgresProviderStore,
    ProviderConflict,
    ProviderNotFound,
    ProviderUnavailable,
)
from pda_persistence.resources import Wakeup
from pda_persistence.retention import PostgresRetentionStore
from pda_persistence.routing import RoutingChat
from pda_persistence.schema import owner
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
from pda_security.tools import Principal, ToolError, ToolRegistry
from pda_worker.runtime import DynamicProviderChatWorker
from pda_worker.sources import SourceSchedule, load_schedules, run_source_schedule

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[4]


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

    async def wait(self) -> None:
        if self._redis is None:
            await asyncio.sleep(1)
            return
        owner_id = await self._resolve_owner()
        if owner_id is None:
            await asyncio.sleep(1)
            return
        await Wakeup(self._redis, owner_id, key_prefix=self._key_prefix).wait()


def _write_setup_token(output: Path, token: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(token)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        if fd >= 0:
            os.close(fd)


def install_pwa_static_routes(
    app: FastAPI,
    *,
    dist_path: Path,
    models_path: Path,
    public_fallback_dir: Path | None = None,
) -> None:
    """Mount static shell assets, PWA manifest/icons, and no-store Service Worker."""
    if (dist_path / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist_path / "assets"))
    icons_dir = dist_path / "icons"
    if not icons_dir.is_dir() and public_fallback_dir is not None:
        icons_dir = public_fallback_dir / "icons"
    if icons_dir.is_dir():
        app.mount("/icons", StaticFiles(directory=icons_dir))
    if models_path.is_dir():
        app.mount("/models", StaticFiles(directory=models_path))

    def resolve_static(filename: str) -> Path:
        candidate = dist_path / filename
        if not candidate.is_file() and public_fallback_dir is not None:
            candidate = public_fallback_dir / filename
        if not candidate.is_file():
            from starlette.exceptions import HTTPException

            raise HTTPException(404)
        return candidate

    @app.get("/manifest.webmanifest")
    async def webmanifest():
        return FileResponse(
            resolve_static("manifest.webmanifest"),
            media_type="application/manifest+json; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/sw.js")
    async def service_worker():
        return FileResponse(
            resolve_static("sw.js"),
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-store", "Service-Worker-Allowed": "/"},
        )

    if (dist_path / "index.html").is_file():

        @app.get("/{path:path}")
        async def shell(path: str):
            if path.startswith(("api/", "health/")):
                from starlette.exceptions import HTTPException

                raise HTTPException(404)
            return FileResponse(
                dist_path / "index.html",
                headers={"Cache-Control": "no-cache"},
            )


def create_env_app(
    config: ServerEnvConfig,
    *,
    migrations_dir: Path | None = None,
    web_dist_dir: Path | None = None,
    web_models_dir: Path | None = None,
    setup_token_output: Path | None = None,
    config_path: Path | None = None,
    boot_providers: tuple[InstallProviderConfig, ...] | None = None,
) -> FastAPI:
    migrations_path = migrations_dir or (ROOT / "migrations")
    dist_path = web_dist_dir or (ROOT / "apps/web/dist")
    models_path = web_models_dir or (ROOT / "apps/web/public/models")
    token_path = setup_token_output or (ROOT / "deploy/.smoke-secrets/setup-token.txt")
    resolved_config_path = config_path or (
        config.config_file
        if config.config_file.is_absolute()
        else ROOT / config.config_file
    )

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
        applied = await apply_migrations(config.postgres_dsn, migrations_path)
        logger.info("database_migrations_ready applied=%s", applied)

        chat_cipher = ensure_key_ring(config.chat_keys_ref, config.active_key_version)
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
        try:
            auth_store = PostgresAuthStore(sessions)
            ephemeral_store = EphemeralConversationStore(
                ttl_seconds=config.ephemeral_ttl_seconds
            )
            chat_store = _AutoProvisionRoutingChat(
                sessions, chat_cipher, ephemeral_store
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
            app.state.mail = mail_store
            app.state.tools.mail_send = MailPolicyBridge(MailAccountService(mail_store))
            command_allowlist = frozenset(config.mcp_command_allowlist)
            integration_store = PostgresIntegrationStore(sessions)
            app.state.mcp_manager = MCPManager(
                integration_store,
                command_allowlist=command_allowlist,
                http_allowlist=frozenset(config.mcp_http_allowlist),
                max_concurrency=config.mcp_max_concurrency,
                transport_factory=lambda integration: build_transport(
                    integration,
                    command_allowlist=command_allowlist,
                    timeout=config.mcp_timeout_seconds,
                    max_concurrency=config.mcp_max_concurrency,
                ),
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
            notification_store = PostgresNotificationStore(sessions, chat_cipher)
            notification_service = NotificationService(notification_store)
            app.state.notification_store = notification_store
            app.state.notifications = notification_service
            app.state.notification_policy_store = PostgresNotificationPolicyStore(
                sessions
            )
            app.state.vapid_keys = vapid_keys
            app.state.vapid_subject = config.vapid_subject
            app.state.push_dispatcher = PushDispatcher(
                notification_service,
                vapid=vapid_keys,
                subject=config.vapid_subject,
            )
            emotion_engine = EmotionEngine(PostgresEmotionStore(sessions))
            memory_engine = MemoryEngine(PostgresMemoryStore(sessions))
            personality_engine = PersonalityEngine(
                PostgresPersonalityStore(sessions, chat_store)
            )
            wakeup = _DynamicWakeup(
                redis_client, sessions, key_prefix=config.redis_key_prefix
            )

            app.state.auth.store = auth_store
            app.state.chat = chat_store
            app.state.retention = PostgresRetentionStore(sessions)
            app.state.characters = PostgresCharacters(chat_store)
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
            if owner_exists is None:
                token = secrets.token_urlsafe(32)
                await app.state.auth.bootstrap(token, time.time() + 1800)
                _write_setup_token(token_path, token)
                logger.warning("owner_setup_pending token_written_to=%s", token_path)
            else:
                if boot_providers:
                    provider_service = ProviderService(
                        provider_store,
                        settings=ProviderAPISettings(
                            slot_root=config.provider_slot_root
                        ),
                    )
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
                            "설치용 Provider 설정을 적용할 수 없습니다.",
                        ) from None
                    logger.info("install_providers_applied count=%s", applied_providers)
                await chat_store.ensure_owner_conversation(owner_exists)
                logger.info("owner_already_registered")
                runtime = getattr(app.state, "decision_runtime", None)
                if runtime is not None:
                    try:
                        await runtime.sync(provider_store, owner_exists)
                    except Exception:
                        logger.exception("decision_provider_runtime_sync_failed")

            redis_ok = await wakeup.reachable()
            logger.info(
                "dependencies_connected postgres=ok redis=%s",
                "ok" if redis_ok else "unavailable",
            )

            worker = DynamicProviderChatWorker(
                chat_store,
                provider_store,
                slot_root=config.provider_slot_root,
                connect_timeout_seconds=config.llm_connect_timeout_seconds,
                include_stream_usage=config.llm_include_stream_usage,
                emotion=emotion_engine,
                memory=memory_engine,
                personality=personality_engine,
                widget_engine=widget_engine,
                tool_service=app.state.tools,
                mcp_manager=app.state.mcp_manager,
                principal_mode=config.auth_mode,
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
                            except Exception:
                                logger.exception("chat_cleanup_error")
                    except ChatUnavailable:
                        logger.warning("chat_worker_storage_unavailable")
                    except Exception:
                        logger.exception("chat_worker_tick_error")
                    await wakeup.wait()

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
            try:
                yield
            finally:
                for task in source_tasks:
                    task.cancel()
                await asyncio.gather(*source_tasks, return_exceptions=True)
                worker_task.cancel()
                with suppress(asyncio.CancelledError):
                    await worker_task
                app.state.auth.store = None
                app.state.chat = None
                app.state.retention = None
                app.state.characters = None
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
                app.state.widget_engine = None
                app.state.notification_store = None
                app.state.notifications = None
                app.state.notification_policy_store = None
                app.state.vapid_keys = None
                app.state.push_dispatcher = None
        finally:
            await engine.dispose()
            if redis_client is not None:
                await redis_client.aclose()

    app = create_app(origin=config.origin, lifespan=lifespan)
    auth_service = install_auth(app, auth_settings, store=None)
    install_tools(app, auth_service, store=None)
    install_providers(
        app,
        store=None,
        settings=ProviderAPISettings(slot_root=config.provider_slot_root),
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


def _configure_logging(*, debug: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger().setLevel(logging.DEBUG if debug else logging.INFO)


def load_boot_install_config(path: Path) -> InstallConfig:
    """Load and validate the install YAML, reporting identifiable startup errors."""
    try:
        return load_install_config(path)
    except InstallConfigError as exc:
        logger.error(
            "install_config_error code=%s file=%s fields=%s",
            exc.code,
            path.name,
            ",".join(str(item.get("field", "")) for item in exc.fields) or "-",
        )
        raise SystemExit(2) from None


def create_env_app_from_env() -> FastAPI:
    """Import-string factory used by uvicorn reload mode."""
    yaml_path = specified_config_path()
    if yaml_path is not None:
        install = load_boot_install_config(yaml_path)
        _configure_logging(debug=install.server.debug)
        return create_env_app(
            install.server,
            config_path=yaml_path,
            boot_providers=install.providers,
        )
    config = ServerEnvConfig.load(ROOT / ".env")
    _configure_logging(debug=config.debug)
    return create_env_app(config)


def main(argv: list[str] | None = None) -> None:
    _configure_logging(debug=False)
    parser = argparse.ArgumentParser(prog="pda_api.server")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to the install configuration YAML (overrides PDA_CONFIG_FILE)",
    )
    args = parser.parse_args(argv)
    yaml_path = specified_config_path(args.config)
    if yaml_path is not None:
        install = load_boot_install_config(yaml_path)
        config = install.server
        boot_providers: tuple[InstallProviderConfig, ...] | None = install.providers
        resolved_config_path: Path | None = yaml_path
        if config.debug:
            os.environ[CONFIG_FILE_ENV] = str(yaml_path)
    else:
        config = ServerEnvConfig.load(ROOT / ".env")
        boot_providers = None
        resolved_config_path = None
    debug = config.debug
    _configure_logging(debug=debug)
    parsed = urlsplit(config.origin)
    port = parsed.port or 443
    host = "127.0.0.1" if parsed.hostname in ("localhost", "127.0.0.1") else "0.0.0.0"
    key_path, cert_path = _ensure_localhost_cert(
        ROOT / "deploy/.smoke-secrets/local-tls"
    )
    if debug:
        uvicorn.run(
            "pda_api.server:create_env_app_from_env",
            factory=True,
            host=host,
            port=port,
            ssl_keyfile=str(key_path),
            ssl_certfile=str(cert_path),
            access_log=True,
            log_level="debug",
            reload=True,
            reload_dirs=[
                str(ROOT / "apps/api/src"),
                str(ROOT / "apps/worker/src"),
                str(ROOT / "packages/agent-runtime/src"),
                str(ROOT / "packages/emotion/src"),
                str(ROOT / "packages/memory/src"),
                str(ROOT / "packages/notifications/src"),
                str(ROOT / "packages/persistence/src"),
                str(ROOT / "packages/providers/src"),
                str(ROOT / "packages/security/src"),
            ],
        )
        return
    app = create_env_app(
        config,
        config_path=resolved_config_path,
        boot_providers=boot_providers,
    )
    uvicorn.run(
        app,
        host=host,
        port=port,
        ssl_keyfile=str(key_path),
        ssl_certfile=str(cert_path),
        access_log=False,
    )


if __name__ == "__main__":
    main()
