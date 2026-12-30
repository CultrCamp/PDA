"""Loopback-only synthetic HTTPS fixture for Passkey browser acceptance."""

import asyncio
import datetime
import ipaddress
import os
import secrets
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx2
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI

from chat_fixture import MODEL, SmokeProvider
from local_chat_preview import PreviewChat
from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_api.providers import ProviderAPISettings, install_providers
from pda_api.server import install_pwa_static_routes
from pda_api.setup import SetupSettings, install_setup
from pda_mcp.manager import MCPManager
from pda_mcp.model import Integration, IntegrationKind, IntegrationSource
from pda_mcp.store import InMemoryIntegrationStore
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCreateRecord,
    ProviderSpeechOptions,
    STTSpeechOptions,
    UsagePolicyConfig,
)
from pda_persistence.settings import ChatCipher

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "synthetic-browser-setup-token-not-a-real-secret-123456"
PORT = int(os.environ.get("PDA_AUTH_PREVIEW_PORT", "9443"))
ORIGIN = f"https://localhost:{PORT}"


def _voice_registry_enabled() -> bool:
    # Only the voice e2e config opts in; providers e2e must start with no seeded
    # providers so its single-provider card locators keep their original meaning.
    return os.environ.get("PDA_PREVIEW_VOICE_REGISTRY", "0") == "1"


def _auth_disabled() -> bool:
    # Opt-in for E2E specs that do not exercise Passkey (already covered by
    # auth.spec.ts): start with a pre-registered owner and auth disabled.
    return os.environ.get("PDA_PREVIEW_AUTH_DISABLED", "0") == "1"


def _synthetic_provider_transport() -> httpx2.MockTransport:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == "https://compat.example.test/v1/models":
            return httpx2.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {"id": "compat-gpt-mini", "object": "model"},
                        {"id": "compat-llama-70b", "object": "model"},
                    ],
                },
            )
        if str(request.url) == "https://decisions.example.test":
            return httpx2.Response(200, json={"status": "ok"})
        if str(request.url) == "https://bad-auth.example.test/v1/models":
            return httpx2.Response(401, json={"error": {"message": "unauthorized"}})
        if _voice_registry_enabled() and str(request.url) == (
            "https://speech.example.test/v1/audio/transcriptions"
        ):
            return httpx2.Response(200, json={"text": "합성 음성 입력"})
        if _voice_registry_enabled() and str(request.url) == (
            "https://speech.example.test/v1/audio/speech"
        ):
            # No GET /models handler for this host: speech must rely on /audio/*.
            return httpx2.Response(
                200,
                content=b"\x01\x00" * 2400,
                headers={"content-type": "audio/pcm"},
            )
        return httpx2.Response(503, json={"error": {"message": "unavailable"}})

    return httpx2.MockTransport(handler)


def preview():
    auth_store = MemoryNormalizedAuthStore()
    provider_store = InMemoryProviderStore(
        ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    )
    mcp_store = InMemoryIntegrationStore()

    async def mcp_discover(integration, config):
        return [
            {
                "inputSchema": {"type": "object"},
                "name": "status",
                "description": "서버 상태를 조회합니다.",
                "effect": "server_read",
            },
            {
                "inputSchema": {"type": "object"},
                "name": "restart",
                "description": "서버를 재시작합니다.",
                "effect": "server_write",
            },
        ]

    async def mcp_widgets(integration, config):
        return [
            {
                "widget_id": "server-card",
                "mode": "template",
                "template": "<p>{{ state }}</p>",
            }
        ]

    mcp_manager = MCPManager(
        mcp_store,
        command_allowlist=frozenset({"python"}),
        cwd_allowlist=frozenset({"/srv/mcp"}),
    )
    mcp_manager.discover = mcp_discover
    mcp_manager.discover_widgets = mcp_widgets

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        with TemporaryDirectory(prefix="pda-auth-chat-preview-") as directory:
            owner_id = auth_store.owner_id or auth_store.pending_owner_id
            app.state.mcp_manager = mcp_manager
            now = datetime.datetime.now(datetime.UTC)
            await mcp_store.create_integration(
                Integration(
                    id=uuid4(),
                    owner_id=owner_id,
                    label="시계",
                    kind=IntegrationKind.NATIVE,
                    source=IntegrationSource.BUNDLED,
                    created_at=now,
                    updated_at=now,
                )
            )
            slot_root = Path(directory) / "provider-slots"
            slot_root.mkdir()
            app.state.providers_settings = ProviderAPISettings(slot_root=slot_root)
            gateway = LLMGateway(
                SmokeProvider(),
                slot_store=LLMSlotStore.initialize(
                    Path(directory) / "slot", subscription_id=owner_id
                ),
                timeout_seconds=4,
            )
            chat_store = PreviewChat(
                MainAgent(gateway, MODEL),
                owner_id=owner_id,
            )
            if os.environ.get("PDA_PREVIEW_SEED_HISTORY", "1") == "1":
                chat_store.seed_archived_conversation(
                    created_at=datetime.datetime(
                        2026, 12, 18, 9, 30, tzinfo=datetime.UTC
                    ),
                    pairs=[
                        (
                            "지난주 서버 백업 상태 알려줘",
                            "지난주 백업은 정상 완료되었고 체크섬도 일치했습니다.",
                        )
                    ],
                )
            app.state.chat = chat_store
            if _voice_registry_enabled():
                await provider_store.create_provider(
                    owner_id,
                    ProviderCreateRecord(
                        provider_key="preview-speech",
                        adapter_type="openai_compatible",
                        endpoint="https://speech.example.test/v1",
                        capabilities=["stt", "tts"],
                        capability_models={
                            "stt": "preview-stt",
                            "tts": "preview-tts",
                        },
                        api_key=None,
                        key_scope_hash=None,
                        timeout_seconds=5,
                        is_default=False,
                        enabled=True,
                        allow_fallback=False,
                        fallback_order=0,
                        usage_policy=UsagePolicyConfig(),
                        speech_options=ProviderSpeechOptions(
                            stt=STTSpeechOptions(language="ko"),
                        ),
                    ),
                )
            task = asyncio.create_task(app.state.chat.run())
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = create_app(origin=ORIGIN, lifespan=lifespan)
    if _auth_disabled():
        # Pre-register the single owner so authorized routes work without a session.
        asyncio.run(
            auth_store.seed_owner(
                auth_store.pending_owner_id,
                now=datetime.datetime.now(datetime.UTC),
            )
        )
        service = install_auth(
            app,
            AuthSettings(origin=ORIGIN, mode="disabled", attempt_limit=200),
            auth_store,
        )
    else:
        service = install_auth(
            app,
            AuthSettings(origin=ORIGIN, attempt_limit=200),
            auth_store,
        )
    install_providers(
        app,
        store=provider_store,
        settings=ProviderAPISettings(),
        transport=_synthetic_provider_transport(),
    )
    setup_dir = TemporaryDirectory(prefix="pda-setup-preview-")
    app.state.setup_preview_dir = setup_dir
    install_setup(
        app,
        settings=SetupSettings(
            config_path=Path(setup_dir.name) / "config.yaml",
            server=ServerEnvConfig.model_validate(
                {
                    "postgres_host": "localhost",
                    "postgres_port": 5432,
                    "postgres_database": "preview",
                    "postgres_username": "preview",
                    "origin": ORIGIN,
                    "timezone": "Asia/Seoul",
                }
            ),
        ),
    )
    if not _auth_disabled():
        asyncio.run(service.bootstrap(TOKEN, 4102444800))
    install_pwa_static_routes(
        app,
        dist_path=ROOT / "apps/web/dist",
        models_path=ROOT / "apps/web/public/models",
        public_fallback_dir=ROOT / "apps/web/public",
    )

    return app


if __name__ == "__main__":
    directory = ROOT / "deploy/.smoke-secrets/auth-preview"
    directory.mkdir(parents=True, exist_ok=True)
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
        .not_valid_after(now + datetime.timedelta(days=1))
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
    key_path, cert_path = directory / "key.pem", directory / "cert.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    os.chmod(key_path, 0o600)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    uvicorn.run(
        preview(),
        host="127.0.0.1",
        port=PORT,
        ssl_keyfile=str(key_path),
        ssl_certfile=str(cert_path),
        access_log=False,
    )
