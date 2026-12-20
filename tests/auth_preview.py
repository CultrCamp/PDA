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

import httpx2
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from chat_fixture import MODEL, SmokeProvider
from local_chat_preview import PreviewChat
from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_api.providers import ProviderAPISettings, install_providers
from pda_persistence.auth import MemoryAuthStore
from pda_persistence.providers import InMemoryProviderStore
from pda_persistence.settings import ChatCipher
from pda_worker.runtime import build_router_from_provider_store

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "synthetic-browser-setup-token-not-a-real-secret-123456"
PORT = int(os.environ.get("PDA_AUTH_PREVIEW_PORT", "9443"))
ORIGIN = f"https://localhost:{PORT}"


def _allowed_local_hosts() -> tuple[str, ...]:
    raw = os.environ.get("PDA_PREVIEW_ALLOWED_LOCAL_HOSTS", "127.0.0.1:11434")
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _live_provider_http() -> bool:
    return os.environ.get("PDA_PREVIEW_LIVE_PROVIDER_HTTP", "0") == "1"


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
        if str(request.url) == "https://bad-auth.example.test/v1/models":
            return httpx2.Response(401, json={"error": {"message": "unauthorized"}})
        return httpx2.Response(503, json={"error": {"message": "unavailable"}})

    return httpx2.MockTransport(handler)


class _ProviderAwarePreviewChat(PreviewChat):
    def __init__(
        self,
        fallback_agent: MainAgent,
        *,
        owner_id,
        provider_store: InMemoryProviderStore,
        slot_root: Path,
        allowed_local_hosts: tuple[str, ...],
        live_http: bool,
    ) -> None:
        super().__init__(fallback_agent, owner_id=owner_id)
        self._fallback_agent = fallback_agent
        self._provider_store = provider_store
        self._slot_root = slot_root
        self._allowed_local_hosts = allowed_local_hosts
        self._live_http = live_http

    async def _reply(self, turn) -> None:
        self._agent = self._fallback_agent
        if self._live_http:
            try:
                router = await build_router_from_provider_store(
                    self._provider_store,
                    self.owner_id,
                    slot_root=self._slot_root,
                    allowed_local_hosts=self._allowed_local_hosts,
                    initialize_missing_slots=True,
                )
                self._agent = MainAgent(router, router.primary.model)
            except ValueError:
                self._agent = self._fallback_agent
        await super()._reply(turn)


def preview():
    auth_store = MemoryAuthStore()
    provider_store = InMemoryProviderStore(
        ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    )
    allowed_hosts = _allowed_local_hosts()
    live_http = _live_provider_http()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        with TemporaryDirectory(prefix="pda-auth-chat-preview-") as directory:
            owner_id = auth_store.state.owner_id or auth_store.state.pending_owner_id
            slot_root = Path(directory) / "provider-slots"
            slot_root.mkdir()
            app.state.providers_settings = ProviderAPISettings(
                allowed_local_hosts=allowed_hosts,
                slot_root=slot_root,
            )
            gateway = LLMGateway(
                SmokeProvider(),
                slot_store=LLMSlotStore.initialize(
                    Path(directory) / "slot", subscription_id=owner_id
                ),
                timeout_seconds=4,
            )
            chat_store = _ProviderAwarePreviewChat(
                MainAgent(gateway, MODEL),
                owner_id=owner_id,
                provider_store=provider_store,
                slot_root=slot_root,
                allowed_local_hosts=allowed_hosts,
                live_http=live_http,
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
            task = asyncio.create_task(app.state.chat.run())
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = create_app(origin=ORIGIN, lifespan=lifespan)
    service = install_auth(
        app,
        AuthSettings(origin=ORIGIN, attempt_limit=200),
        auth_store,
    )
    install_providers(
        app,
        store=provider_store,
        settings=ProviderAPISettings(allowed_local_hosts=allowed_hosts),
        transport=None if live_http else _synthetic_provider_transport(),
    )
    asyncio.run(service.bootstrap(TOKEN, 4102444800))
    app.mount("/assets", StaticFiles(directory=ROOT / "apps/web/dist/assets"))
    icons_dir = (
        ROOT / "apps/web/dist/icons"
        if (ROOT / "apps/web/dist/icons").is_dir()
        else ROOT / "apps/web/public/icons"
    )
    if icons_dir.is_dir():
        app.mount("/icons", StaticFiles(directory=icons_dir))
    app.mount("/models", StaticFiles(directory=ROOT / "apps/web/public/models"))

    @app.get("/manifest.webmanifest")
    async def webmanifest():
        candidate = ROOT / "apps/web/dist/manifest.webmanifest"
        if not candidate.is_file():
            candidate = ROOT / "apps/web/public/manifest.webmanifest"
        if not candidate.is_file():
            from starlette.exceptions import HTTPException

            raise HTTPException(404)
        return FileResponse(
            candidate,
            media_type="application/manifest+json; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/sw.js")
    async def service_worker():
        candidate = ROOT / "apps/web/dist/sw.js"
        if not candidate.is_file():
            candidate = ROOT / "apps/web/public/sw.js"
        if not candidate.is_file():
            from starlette.exceptions import HTTPException

            raise HTTPException(404)
        return FileResponse(
            candidate,
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-store", "Service-Worker-Allowed": "/"},
        )

    @app.get("/{path:path}")
    async def shell(path: str):
        if path.startswith(("api/", "health/")):
            from starlette.exceptions import HTTPException

            raise HTTPException(404)
        return FileResponse(
            ROOT / "apps/web/dist/index.html",
            headers={"Cache-Control": "no-cache"},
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
