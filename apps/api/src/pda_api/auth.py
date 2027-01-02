"""Passkey authentication for a single owner (FR-12/26/27)."""

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import secrets
import time
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.responses import JSONResponse
from fido2.server import Fido2Server, reject_cross_origin
from fido2.utils import websafe_decode, websafe_encode
from fido2.webauthn import (
    AttestedCredentialData,
    AuthenticationResponse,
    AuthenticatorData,
    PublicKeyCredentialRpEntity,
    PublicKeyCredentialUserEntity,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator
from starlette.exceptions import HTTPException

from pda_api.server_locale import current_locale
from pda_logging.context import get_trace, trace_scope
from pda_logging.logging_audit import AuditRecord
from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_credentials import (
    NewChallenge,
    NewPasskeyCredential,
    NewRecoveryCode,
    PasskeyCredentialRecord,
    RecoveryCodeRecord,
)
from pda_persistence.auth_devices import (
    AuthAuditRecord,
    DeviceKeyRecord,
    DeviceRecord,
    NewDevice,
    NewDeviceKey,
    is_device_trust_active,
)
from pda_persistence.auth_proof import (
    DeviceProofAuditRecord,
    DeviceProofChallengeContext,
    MemoryJtiReplayStore,
    _load_public_key,
    hash_challenge,
    verify_device_proof,
)
from pda_persistence.auth_sessions import (
    AuthMethod,
    NewSession,
    NewSessionToken,
    SessionRecord,
    TokenSessionView,
    is_token_valid_for_auth,
)
from pda_persistence.auth_store import (
    MemoryNormalizedAuthStore,
    NormalizedAuthStoreProtocol,
    NormalizedAuthTx,
)
from pda_persistence.i18n import translate_server_message
from pda_security.audit_bridge import (
    AUTH_POLICY_VERSION,
    AuditBridgeResult,
    AuthAuditBridge,
    auth_audit_record,
    emit_audit_write_failed,
    normalize_trace_id,
)

COOKIE = "__Host-pda-session"
FLOW = "__Host-pda-ceremony"
CSRF = "__Host-pda-csrf"
DEVICE_PROOF_HEADER = "x-pda-device-proof"
RECOVERY_KDF_ITERATIONS = 100_000
MAX_RECOVERY_KDF_ITERATIONS = 1_000_000
DEVICE_PROTECTIONS = frozenset(
    {"software_non_extractable", "browser_managed", "hardware_backed", "unknown"}
)
MAX_ACTIVE_CHALLENGES = 32
AUTH_ERROR_MESSAGES = {
    "device_proof_required": "디바이스 증명이 필요합니다.",
    "device_proof_invalid": "디바이스 증명을 확인할 수 없습니다.",
    "device_revoked": "폐기된 디바이스입니다.",
    "device_trust_expired": "디바이스 신뢰가 만료되었습니다.",
    "step_up_required": "최근 사용자 검증이 필요합니다.",
    "challenge_invalid": "요청 챌린지가 유효하지 않습니다.",
    "session_expired": "세션이 만료되었습니다.",
    "session_idle_expired": "세션이 유휴 상태로 만료되었습니다.",
    "session_revoked": "세션이 폐기되었습니다.",
    "auth_unavailable": "인증 저장소를 사용할 수 없습니다.",
    "csrf_rejected": "CSRF 토큰이 유효하지 않습니다.",
    "rate_limited": "요청 한도를 초과했습니다.",
    "invalid_request": "입력값을 확인해 주세요.",
    "connection_ticket_required": "연결 티켓이 필요합니다.",
    "connection_ticket_invalid": "연결 티켓이 유효하지 않습니다.",
    "connection_reproof_required": "연결 재증명이 필요합니다.",
}
logger = logging.getLogger(__name__)


def _emit_auth_audit_write_failed(
    *,
    action: str,
    denied: bool,
    request: Request | WebSocket | None = None,
    trace_id: str | UUID | None = None,
    stage: str | None = None,
) -> None:
    """Emit the safe auth ``audit.write_failed`` event with trace context."""
    updates: dict[str, str] = {}
    current = get_trace()
    if current is None or current.trace_id is None:
        resolved_trace = normalize_trace_id(trace_id) or normalize_trace_id(
            getattr(getattr(request, "state", None), "trace_id", None)
        )
        if resolved_trace is not None:
            updates["trace_id"] = resolved_trace
    if current is None or current.request_id is None:
        resolved_request = normalize_trace_id(
            getattr(getattr(request, "state", None), "request_id", None)
        )
        if resolved_request is not None:
            updates["request_id"] = resolved_request
    try:
        if updates:
            with trace_scope(None, **updates):
                emit_audit_write_failed(
                    domain="auth", action=action, denied=denied, stage=stage
                )
        else:
            emit_audit_write_failed(
                domain="auth", action=action, denied=denied, stage=stage
            )
    except Exception:  # noqa: BLE001 - logging must never propagate
        return

CONNECTION_PURPOSES = frozenset({"events_ws", "events_sse", "voice_ws"})
CONNECTION_REPROOF_HTM = "POST"
CONNECTION_REPROOF_PATH = "/api/v1/auth/connection-reproof"
CONNECTION_DB_RECHECK_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class ConnectionBinding:
    owner_id: UUID
    session_id: UUID | None
    device_id: UUID | None
    purpose: str
    binding_level: int
    via_ticket: bool = False


def parse_reproof_frame(message: object) -> tuple[str | None, str | None] | None:
    """Parse an ``auth.reproof`` challenge response from WS/voice JSON."""
    if not isinstance(message, dict):
        return None
    kind = message.get("type")
    if kind not in ("auth.reproof", "auth.reproof.response"):
        return None
    payload = message.get("payload")
    source = payload if isinstance(payload, dict) else message
    raw_challenge = source.get("challenge", message.get("challenge"))
    raw_proof = source.get("proof", message.get("proof"))
    return (
        raw_challenge if isinstance(raw_challenge, str) else None,
        raw_proof if isinstance(raw_proof, str) else None,
    )


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def canonical_uri(request: Request | WebSocket) -> str:
    """Canonical request URI for Device Proof ``htu`` binding."""
    url = request.url
    scheme = url.scheme.lower()
    hostname = (url.hostname or "").lower()
    if ":" in hostname:
        hostname = f"[{hostname}]"
    port = url.port
    default_port = 443 if scheme in ("https", "wss") else 80
    netloc = hostname if port is None or port == default_port else f"{hostname}:{port}"
    path = url.path or "/"
    query = url.query
    return f"{scheme}://{netloc}{path}" + (f"?{query}" if query else "")


def _request_method(request: Request | WebSocket) -> str:
    return "GET" if isinstance(request, WebSocket) else request.method


ACTIVITY_HTTP_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
USER_ACTIVITY_PATH_PREFIXES = (
    "/api/v1/chat",
    "/api/v1/turns",
    "/api/v1/messages",
    "/api/v1/conversations",
    "/api/v1/voice",
    "/api/v1/speech",
    "/api/v1/settings",
    "/api/v1/user",
    "/api/v1/users",
    "/api/v1/character",
    "/api/v1/characters",
    "/api/v1/providers",
    "/api/v1/integrations",
    "/api/v1/mail",
    "/api/v1/memories",
    "/api/v1/knowledge",
    "/api/v1/notifications",
    "/api/v1/push",
    "/api/v1/jobs",
    "/api/v1/dead-letters",
    "/api/v1/setup",
    "/api/v1/timezone",
    "/api/v1/diagnostics",
    "/api/v1/vision",
    "/api/v1/capture",
    "/api/v1/attachments",
    "/api/v1/ephemeral",
    "/api/v1/proactive",
)
NON_ACTIVITY_PATH_PREFIXES = (
    "/api/v1/auth",
    "/api/v1/events",
    "/api/v1/tools",
    "/api/v1/ops",
)


def _path_matches_prefix(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(f"{prefix}/")


def is_user_activity_request(request: Request | WebSocket) -> bool:
    """Classify server-side whether a request is genuine user activity.

    Only mutating user-facing endpoints count. Polling, reads, SSE/WS
    connection setup, reconnect/revalidation and auth proof/rotation/list
    commands never extend idle. Client-supplied headers, flags and timestamps
    are ignored: the server route, method and clock are authoritative.
    """
    scope = getattr(request, "scope", None)
    if isinstance(request, WebSocket) or (
        isinstance(scope, dict) and scope.get("type") == "websocket"
    ):
        # A WebSocket handshake or keepalive is not user activity. Callers
        # record activity explicitly only for an accepted user message.
        return False
    method = getattr(request, "method", None)
    if not isinstance(method, str) and isinstance(scope, dict):
        method = scope.get("method")
    if not isinstance(method, str) or method.upper() not in ACTIVITY_HTTP_METHODS:
        return False
    url = getattr(request, "url", None)
    path = getattr(url, "path", None)
    if not isinstance(path, str) and isinstance(scope, dict):
        path = scope.get("path")
    if not isinstance(path, str):
        return False
    normalized = path.rstrip("/") or "/"
    if any(
        _path_matches_prefix(normalized, prefix)
        for prefix in NON_ACTIVITY_PATH_PREFIXES
    ):
        return False
    return any(
        _path_matches_prefix(normalized, prefix)
        for prefix in USER_ACTIVITY_PATH_PREFIXES
    )


def _proof_payload(proof: str) -> dict | None:
    """Decode unverified JWS payload; callers still verify the signature."""
    segments = proof.split(".")
    if len(segments) != 3 or any(not segment for segment in segments):
        return None
    try:
        padded = segments[1] + "=" * (-len(segments[1]) % 4)
        parsed = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except ValueError, UnicodeDecodeError, binascii.Error:
        return None
    return parsed if isinstance(parsed, dict) else None


class _TxDeviceProofLookup:
    """Read-only Device Proof lookups bound to one auth transaction."""

    def __init__(self, tx: NormalizedAuthTx) -> None:
        self._tx = tx

    async def get_device_key_by_key_id(self, key_id: str) -> DeviceKeyRecord | None:
        return await self._tx.devices.get_device_key_by_key_id(key_id)

    async def get_device(self, device_id: UUID) -> DeviceRecord | None:
        return await self._tx.devices.get_device(device_id)

    async def get_session(self, session_id: UUID) -> SessionRecord | None:
        return await self._tx.sessions.lock_session(session_id)


class _RegistrationDeviceProofLookup(_TxDeviceProofLookup):
    """Lookup adapter exposing the not-yet-persisted registration Device/Key."""

    def __init__(
        self,
        tx: NormalizedAuthTx,
        device: DeviceRecord,
        key: DeviceKeyRecord,
    ) -> None:
        super().__init__(tx)
        self._device = device
        self._key = key

    async def get_device_key_by_key_id(self, key_id: str) -> DeviceKeyRecord | None:
        return self._key if key_id == self._key.key_id else None

    async def get_device(self, device_id: UUID) -> DeviceRecord | None:
        return self._device if device_id == self._device.id else None


class _RetrustDeviceProofLookup(_TxDeviceProofLookup):
    """Allow an expired Device only for the explicit UV re-trust command."""

    def __init__(self, tx: NormalizedAuthTx, device: DeviceRecord) -> None:
        super().__init__(tx)
        self._device = device

    async def get_device(self, device_id: UUID) -> DeviceRecord | None:
        device = await super().get_device(device_id)
        if device is None or device.id != self._device.id:
            return device
        if device.revoked_at is not None or device.trust_state == "revoked":
            return device
        if device.trust_state not in ("trusted", "expired"):
            return device
        return replace(device, trust_state="trusted", trust_expires_at=None)

    async def get_session(self, session_id: UUID) -> SessionRecord | None:
        session = await super().get_session(session_id)
        if session is None or session.device_id is not None:
            return session
        # A Level 0 passkey session may prove the target Device after natural
        # trust expiry; the verifier still checks the session is live.
        return replace(session, device_id=self._device.id)


class _PendingDeviceKeyLookup(_TxDeviceProofLookup):
    """Lookup adapter exposing a not-yet-persisted replacement Device Key."""

    def __init__(
        self,
        tx: NormalizedAuthTx,
        device: DeviceRecord,
        key: DeviceKeyRecord,
    ) -> None:
        super().__init__(tx)
        self._device = device
        self._key = key

    async def get_device_key_by_key_id(self, key_id: str) -> DeviceKeyRecord | None:
        return self._key if key_id == self._key.key_id else None

    async def get_device(self, device_id: UUID) -> DeviceRecord | None:
        return self._device if device_id == self._device.id else None


def _iso_timestamp(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _contains_control_characters(value: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def _device_key_state(keys: list[DeviceKeyRecord], now_dt: datetime) -> str:
    if any(
        key.revoked_at is None
        and key.retired_at is None
        and (key.expires_at is None or key.expires_at > now_dt)
        for key in keys
    ):
        return "active"
    if any(key.revoked_at is not None for key in keys):
        return "revoked"
    if any(key.retired_at is not None for key in keys):
        return "retired"
    return "missing"


def utc_now(now: float | None = None) -> datetime:
    return datetime.fromtimestamp(time.time() if now is None else now, tz=UTC)


def recovery_digest(
    salt: str, code: str, iterations: int = RECOVERY_KDF_ITERATIONS
) -> str:
    derived = hashlib.pbkdf2_hmac(
        "sha256", code.encode("utf-8"), bytes.fromhex(salt), iterations
    )
    return f"pbkdf2_sha256${iterations}${derived.hex()}"


def verify_recovery_code(entry: RecoveryCodeRecord, code: str) -> bool:
    if entry.digest.startswith("pbkdf2_sha256$"):
        parts = entry.digest.split("$")
        if len(parts) != 3:
            return False
        try:
            iterations = int(parts[1])
            salt = bytes.fromhex(entry.salt)
            expected = bytes.fromhex(parts[2])
        except ValueError:
            return False
        if iterations <= 0 or iterations > MAX_RECOVERY_KDF_ITERATIONS or not expected:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", code.encode("utf-8"), salt, iterations)
        return secrets.compare_digest(actual, expected)
    return secrets.compare_digest(entry.digest, digest(entry.salt + code))


def attested_credential_data(
    credential: PasskeyCredentialRecord,
) -> AttestedCredentialData:
    credential_id = websafe_decode(credential.credential_id)
    aaguid = (credential.aaguid or UUID(int=0)).bytes
    return AttestedCredentialData(
        aaguid
        + len(credential_id).to_bytes(2, "big")
        + credential_id
        + credential.public_key
    )


class AuthFailure(HTTPException):
    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(status_code)
        self.code = code


class AuthSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    origin: str
    mode: Literal["enforce", "disabled"] = "enforce"
    idle_seconds: PositiveInt = 1800
    absolute_seconds: PositiveInt = 86400
    level1_idle_seconds: PositiveInt = 7 * 86400
    level1_absolute_seconds: PositiveInt = 30 * 86400
    session_rotation_seconds: PositiveInt = 24 * 3600
    challenge_seconds: PositiveInt = 120
    reauth_seconds: PositiveInt = 300
    recovery_seconds: PositiveInt = 2592000
    token_grace_seconds: PositiveInt = 60
    activity_write_interval_seconds: int = Field(default=60, ge=0)
    proof_iat_window_seconds: PositiveInt = 60
    connection_reproof_seconds: PositiveInt = 300
    connection_ticket_seconds: PositiveInt = 30
    device_trust_seconds: PositiveInt = 180 * 86400
    attempt_limit: PositiveInt = 20
    attempt_window: PositiveInt = 300
    api_limit: PositiveInt = 600
    api_window: PositiveInt = 60
    tool_limit: PositiveInt = 600
    tool_window: PositiveInt = 60

    @model_validator(mode="after")
    def canonical(self):
        url = urlsplit(self.origin)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.path
            or url.query
            or url.fragment
            or self.origin != f"https://{url.netloc.lower()}"
        ):
            raise ValueError("Canonical HTTPS origin required")
        if self.idle_seconds > self.absolute_seconds:
            raise ValueError("idle_seconds must not exceed absolute_seconds")
        if self.level1_idle_seconds > self.level1_absolute_seconds:
            raise ValueError(
                "level1_idle_seconds must not exceed level1_absolute_seconds"
            )
        if self.token_grace_seconds >= self.session_rotation_seconds:
            raise ValueError(
                "token_grace_seconds must be less than session_rotation_seconds"
            )
        if self.proof_iat_window_seconds >= self.challenge_seconds:
            raise ValueError(
                "proof_iat_window_seconds must be less than challenge_seconds"
            )
        return self


class ConnectionRegistration:
    """Handle for one live connection's revocation wake-up event."""

    def __init__(self, service: AuthService, key: int) -> None:
        self._service = service
        self._key = key
        self.event = asyncio.Event()
        self._released = False

    def unregister(self) -> None:
        if self._released:
            return
        self._released = True
        self._service._connections.pop(self._key, None)

    async def __aenter__(self) -> asyncio.Event:
        return self.event

    async def __aexit__(self, *_exc: object) -> None:
        self.unregister()

    def __enter__(self) -> asyncio.Event:
        return self.event

    def __exit__(self, *_exc: object) -> None:
        self.unregister()

    def __iter__(self):
        yield self.event
        yield self

    def is_set(self) -> bool:
        return self.event.is_set()

    async def wait(self) -> bool:
        return await self.event.wait()

    def set(self) -> None:
        self.event.set()

    def clear(self) -> None:
        self.event.clear()


class AuthService:
    def __init__(
        self,
        settings: AuthSettings,
        store: NormalizedAuthStoreProtocol | None,
        *,
        audit_bridge: AuthAuditBridge | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.audit_bridge = (
            audit_bridge if audit_bridge is not None else AuthAuditBridge()
        )
        self.server = Fido2Server(
            PublicKeyCredentialRpEntity(
                id=urlsplit(settings.origin).hostname, name="PDA"
            ),
            verify_origin=lambda origin: origin == settings.origin,
            verify_top_origin=reject_cross_origin,
            timeout=settings.challenge_seconds * 1000,
        )
        self._connections: dict[
            int,
            tuple[
                UUID | None,
                UUID | None,
                UUID | None,
                asyncio.Event,
                asyncio.AbstractEventLoop | None,
            ],
        ] = {}
        self._connection_seq = 0
        self._pending_revocations: list[
            tuple[UUID | None, UUID | None, UUID | None]
        ] = []

    def boundary(self, request: Request | WebSocket, *, mutation: bool = False) -> None:
        scheme = "wss" if isinstance(request, WebSocket) else "https"
        expected = urlsplit(self.settings.origin)
        # The ingress must replace forwarded hosts and keep the backend private.
        forwarded_hosts = request.headers.getlist("x-forwarded-host")
        host = request.headers.get("host")
        if forwarded_hosts:
            host = forwarded_hosts[0] if len(forwarded_hosts) == 1 else None
        if request.url.scheme != scheme or host != expected.netloc:
            raise AuthFailure(403, "transport_or_host_rejected")
        origin = request.headers.get("origin")
        if (origin is not None and origin != self.settings.origin) or (
            mutation and origin is None
        ):
            raise AuthFailure(403, "origin_rejected")
        if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            raise AuthFailure(403, "cross_site_rejected")

    def transaction(self) -> AbstractAsyncContextManager[NormalizedAuthTx]:
        if self.store is None:
            raise AuthUnavailable
        return self.store.transaction()

    def candidate_owner_id(self) -> UUID:
        if isinstance(self.store, MemoryNormalizedAuthStore):
            return self.store.pending_owner_id
        return uuid4()

    def session_idle_seconds(self, binding_level: int) -> int:
        if binding_level >= 1:
            return self.settings.level1_idle_seconds
        return self.settings.idle_seconds

    def session_absolute_seconds(self, binding_level: int) -> int:
        if binding_level >= 1:
            return self.settings.level1_absolute_seconds
        return self.settings.absolute_seconds

    def register_connection(
        self,
        session_id: UUID | None,
        device_id: UUID | None,
        owner_id: UUID | None = None,
    ) -> ConnectionRegistration:
        """Register a live connection for immediate revocation wake-ups."""
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        self._connection_seq += 1
        key = self._connection_seq
        registration = ConnectionRegistration(self, key)
        self._connections[key] = (
            session_id,
            device_id,
            owner_id,
            registration.event,
            loop,
        )
        return registration

    def _wake_connection(
        self, event: asyncio.Event, loop: asyncio.AbstractEventLoop | None
    ) -> None:
        if loop is None or not loop.is_running():
            event.set()
            return
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if current is loop:
            event.set()
        else:
            loop.call_soon_threadsafe(event.set)

    def notify_revoked(
        self,
        session_id: UUID | None = None,
        device_id: UUID | None = None,
        owner_id: UUID | None = None,
    ) -> None:
        """Wake matching live connections after a revocation/logout commit."""
        if session_id is None and device_id is None and owner_id is None:
            return
        for (
            conn_session,
            conn_device,
            conn_owner,
            event,
            loop,
        ) in list(self._connections.values()):
            if (
                (session_id is not None and conn_session == session_id)
                or (device_id is not None and conn_device == device_id)
                or (owner_id is not None and conn_owner == owner_id)
            ):
                self._wake_connection(event, loop)

    def _queue_revocation(
        self,
        *,
        session_id: UUID | None = None,
        device_id: UUID | None = None,
        owner_id: UUID | None = None,
    ) -> None:
        if session_id is None and device_id is None and owner_id is None:
            return
        self._pending_revocations.append((session_id, device_id, owner_id))

    def flush_pending_revocations(self) -> None:
        pending, self._pending_revocations = self._pending_revocations, []
        for session_id, device_id, owner_id in pending:
            self.notify_revoked(
                session_id=session_id, device_id=device_id, owner_id=owner_id
            )

    def clear_pending_revocations(self) -> None:
        self._pending_revocations.clear()

    async def connection_valid(
        self,
        *,
        session_id: UUID | None,
        device_id: UUID | None,
        owner_id: UUID,
    ) -> bool:
        """Re-check live session/device/key authority from the shared store."""
        try:
            async with self.transaction() as tx:
                now_dt = utc_now()
                owner = await tx.devices.get_owner()
                if owner is None or owner.id != owner_id:
                    return False
                if session_id is None:
                    return True
                session = await tx.sessions.lock_session(session_id)
                if session is None or session.revoked_at is not None:
                    return False
                if session.owner_id != owner_id or session.recovery:
                    return False
                absolute = await self.effective_absolute_expires_at(
                    tx,
                    issued_at=session.issued_at,
                    binding_level=session.binding_level,
                    device_id=session.device_id,
                    stored_absolute_expires_at=session.absolute_expires_at,
                    now_dt=now_dt,
                )
                if now_dt >= absolute:
                    return False
                idle = self.session_idle_seconds(session.binding_level)
                if session.last_activity_at + timedelta(seconds=idle) <= now_dt:
                    return False
                if session.binding_level >= 1:
                    if device_id is None or session.device_id != device_id:
                        return False
                    device = await tx.devices.get_device(device_id)
                    if (
                        device is None
                        or device.revoked_at is not None
                        or device.trust_state == "revoked"
                    ):
                        return False
                    if not is_device_trust_active(device, now=now_dt):
                        return False
                    keys = await tx.devices.list_device_keys(device_id)
                    if not any(
                        key.revoked_at is None
                        and key.retired_at is None
                        and (key.expires_at is None or key.expires_at > now_dt)
                        for key in keys
                    ):
                        return False
                elif device_id is not None:
                    return False
                return True
        except AuthUnavailable:
            return False

    async def authorize_connection(
        self,
        request: Request | WebSocket,
        *,
        purpose: str,
    ) -> ConnectionBinding:
        """Authorize a long-lived WS/SSE/voice connection.

        A single-use connection ticket is consumed when one is presented. Without
        a ticket, a cookie-authenticated session is treated as a request from a
        registered trusted device and accepted for the stream connection, while
        missing, revoked, expired and recovery sessions are still rejected.
        """
        if purpose not in CONNECTION_PURPOSES:
            raise AuthFailure(401, "challenge_invalid")
        mutation = isinstance(request, WebSocket)
        try:
            self.boundary(request, mutation=mutation)
        except HTTPException as exc:
            await self.record_rejection(request, "request_boundary", exc)
            raise
        raw_tickets = request.query_params.getlist("ticket")
        raw_ticket = raw_tickets[0] if len(raw_tickets) == 1 else None
        if len(raw_tickets) > 1:
            raise AuthFailure(401, "challenge_invalid")
        async with self.transaction() as tx:
            now_dt = utc_now()
            owner = await tx.devices.get_owner()
            if owner is None:
                raise HTTPException(401)
            if raw_ticket is not None:
                binding = await self._consume_connection_ticket(
                    tx, raw_ticket, purpose, owner.id, now_dt
                )
            elif self.settings.mode == "disabled":
                raw_cookie = request.cookies.get(COOKIE, "")
                view = (
                    await tx.sessions.find_token(digest(raw_cookie))
                    if raw_cookie
                    else None
                )
                if (
                    view is not None
                    and view.revoked_at is None
                    and view.token_revoked_at is None
                    and not view.recovery
                ):
                    if view.binding_level >= 1:
                        await self._require_trusted_device(tx, view.device_id, now_dt)
                    binding = ConnectionBinding(
                        owner_id=owner.id,
                        session_id=view.session_id,
                        device_id=view.device_id,
                        purpose=purpose,
                        binding_level=view.binding_level,
                    )
                else:
                    binding = ConnectionBinding(
                        owner_id=owner.id,
                        session_id=None,
                        device_id=None,
                        purpose=purpose,
                        binding_level=0,
                    )
            else:
                session = await self.resolve_session(
                    tx, request, now_dt, enforce_device_proof=False
                )
                if session.recovery:
                    raise HTTPException(401)
                if session.binding_level >= 1:
                    await self._require_trusted_device(tx, session.device_id, now_dt)
                binding = ConnectionBinding(
                    owner_id=owner.id,
                    session_id=session.session_id,
                    device_id=session.device_id,
                    purpose=purpose,
                    binding_level=session.binding_level,
                )
        state = request.state
        state.connection = binding
        state.connection_owner_id = binding.owner_id
        state.connection_session_id = binding.session_id
        state.connection_device_id = binding.device_id
        state.connection_purpose = binding.purpose
        state.connection_binding_level = binding.binding_level
        return binding

    async def _require_trusted_device(
        self,
        tx: NormalizedAuthTx,
        device_id: UUID | None,
        now_dt: datetime,
    ) -> None:
        """Reject stream connections from a missing, revoked or expired device."""
        if device_id is None:
            raise AuthFailure(401, "device_proof_invalid")
        device = await tx.devices.get_device(device_id)
        if device is None:
            raise AuthFailure(401, "device_proof_invalid")
        if device.revoked_at is not None or device.trust_state == "revoked":
            raise AuthFailure(401, "device_revoked")
        if not is_device_trust_active(device, now=now_dt):
            raise AuthFailure(401, "device_trust_expired")

    async def _consume_connection_ticket(
        self,
        tx: NormalizedAuthTx,
        raw_ticket: str,
        purpose: str,
        owner_id: UUID,
        now_dt: datetime,
    ) -> ConnectionBinding:
        if not raw_ticket or len(raw_ticket) > 512:
            raise AuthFailure(401, "challenge_invalid")
        ticket_hash = digest(raw_ticket)
        expected_binding = f"{self.settings.origin}:{purpose}"
        expected_action = digest(purpose)
        record = await tx.get_challenge_by_hash(ticket_hash)
        if (
            record is None
            or record.purpose != "connection_ticket"
            or record.binding_type != "connection"
            or record.binding_id != expected_binding
            or record.action_hash != expected_action
        ):
            raise AuthFailure(401, "challenge_invalid")
        consumed = await tx.credentials.consume_challenge(
            challenge_hash=ticket_hash,
            purpose="connection_ticket",
            binding_type="connection",
            binding_id=expected_binding,
            session_id=record.session_id,
            device_id=record.device_id,
            action_hash=expected_action,
            now=now_dt,
        )
        if consumed is None:
            raise AuthFailure(401, "challenge_invalid")
        session_id = consumed.session_id
        device_id = consumed.device_id
        if session_id is None:
            raise AuthFailure(401, "challenge_invalid")
        session = await tx.sessions.lock_session(session_id)
        if session is None:
            raise AuthFailure(401, "session_missing")
        if session.revoked_at is not None:
            raise AuthFailure(401, "session_revoked")
        if session.owner_id != owner_id or session.recovery:
            raise AuthFailure(401, "challenge_invalid")
        absolute = await self.effective_absolute_expires_at(
            tx,
            issued_at=session.issued_at,
            binding_level=session.binding_level,
            device_id=session.device_id,
            stored_absolute_expires_at=session.absolute_expires_at,
            now_dt=now_dt,
        )
        if now_dt >= absolute:
            raise AuthFailure(401, "session_expired")
        idle = self.session_idle_seconds(session.binding_level)
        if session.last_activity_at + timedelta(seconds=idle) <= now_dt:
            raise AuthFailure(401, "session_idle_expired")
        if session.binding_level >= 1:
            if device_id is None or session.device_id != device_id:
                raise AuthFailure(401, "challenge_invalid")
            device = await tx.devices.get_device(device_id)
            if device is None:
                raise AuthFailure(401, "device_proof_invalid")
            if device.revoked_at is not None or device.trust_state == "revoked":
                raise AuthFailure(401, "device_revoked")
            if not is_device_trust_active(device, now=now_dt):
                raise AuthFailure(401, "device_trust_expired")
            keys = await tx.devices.list_device_keys(device_id)
            if not any(
                key.revoked_at is None
                and key.retired_at is None
                and (key.expires_at is None or key.expires_at > now_dt)
                for key in keys
            ):
                raise AuthFailure(401, "device_proof_invalid")
        elif device_id is not None:
            raise AuthFailure(401, "challenge_invalid")
        return ConnectionBinding(
            owner_id=owner_id,
            session_id=session_id,
            device_id=device_id,
            purpose=purpose,
            binding_level=session.binding_level,
            via_ticket=True,
        )

    async def issue_connection_ticket(
        self,
        tx: NormalizedAuthTx,
        session: TokenSessionView,
        raw_purpose: object,
        now_dt: datetime,
    ) -> dict:
        if not isinstance(raw_purpose, str) or raw_purpose not in CONNECTION_PURPOSES:
            raise AuthFailure(422, "invalid_request")
        if session.binding_level >= 1 and session.device_id is None:
            raise AuthFailure(401, "device_proof_invalid")
        if (
            await tx.credentials.count_active_challenges(now=now_dt)
            >= MAX_ACTIVE_CHALLENGES
        ):
            raise AuthFailure(429, "rate_limited")
        ticket = secrets.token_urlsafe(32)
        inserted = await tx.credentials.insert_challenge(
            NewChallenge(
                purpose="connection_ticket",
                challenge_hash=digest(ticket),
                binding_type="connection",
                binding_id=f"{self.settings.origin}:{raw_purpose}",
                created_at=now_dt,
                expires_at=now_dt
                + timedelta(seconds=self.settings.connection_ticket_seconds),
                session_id=session.session_id,
                device_id=session.device_id,
                action_hash=digest(raw_purpose),
                state={},
            )
        )
        if not inserted:
            raise AuthFailure(429, "rate_limited")
        return {
            "ticket": ticket,
            "purpose": raw_purpose,
            "expires_in": self.settings.connection_ticket_seconds,
        }

    async def issue_connection_reproof_challenge(
        self, session_id: UUID, device_id: UUID
    ) -> str:
        now_dt = utc_now()
        async with self.transaction() as tx:
            session = await tx.sessions.lock_session(session_id)
            if (
                session is None
                or session.revoked_at is not None
                or session.recovery
                or session.binding_level < 1
                or session.device_id != device_id
            ):
                raise AuthFailure(401, "session_revoked")
            device = await tx.devices.get_device(device_id)
            if (
                device is None
                or device.revoked_at is not None
                or device.trust_state == "revoked"
            ):
                raise AuthFailure(401, "device_revoked")
            if not is_device_trust_active(device, now=now_dt):
                raise AuthFailure(401, "device_trust_expired")
            keys = await tx.devices.list_device_keys(device_id)
            if not any(
                key.revoked_at is None
                and key.retired_at is None
                and (key.expires_at is None or key.expires_at > now_dt)
                for key in keys
            ):
                raise AuthFailure(401, "device_proof_invalid")
            if (
                await tx.credentials.count_active_challenges(now=now_dt)
                >= MAX_ACTIVE_CHALLENGES
            ):
                raise AuthFailure(429, "rate_limited")
            challenge = secrets.token_urlsafe(32)
            inserted = await tx.credentials.insert_challenge(
                NewChallenge(
                    purpose="device_proof",
                    challenge_hash=hash_challenge(challenge),
                    binding_type="device",
                    binding_id=str(device_id),
                    created_at=now_dt,
                    expires_at=now_dt
                    + timedelta(seconds=self.settings.challenge_seconds),
                    session_id=session_id,
                    device_id=device_id,
                    action_hash=digest("connection-reproof"),
                    state={},
                )
            )
            if not inserted:
                raise AuthFailure(429, "rate_limited")
            return challenge

    async def verify_connection_reproof(
        self,
        session_id: UUID,
        device_id: UUID,
        challenge: str,
        proof: str,
    ) -> bool:
        if not isinstance(challenge, str) or not challenge:
            return False
        if not isinstance(proof, str) or not proof.strip():
            return False
        now_dt = utc_now()
        async with self.transaction() as tx:
            consumed = False

            async def consume(context: DeviceProofChallengeContext) -> bool:
                nonlocal consumed
                if context.device_id != device_id or context.session_id != session_id:
                    return False
                record = await tx.credentials.consume_challenge(
                    challenge_hash=context.challenge_hash,
                    purpose="device_proof",
                    binding_type="device",
                    binding_id=str(device_id),
                    session_id=session_id,
                    device_id=device_id,
                    action_hash=digest("connection-reproof"),
                    now=now_dt,
                )
                if record is None:
                    return False
                consumed = True
                return True

            result = await verify_device_proof(
                proof=proof,
                expected_aud=self.settings.origin,
                expected_htm=CONNECTION_REPROOF_HTM,
                expected_htu=f"{self.settings.origin}{CONNECTION_REPROOF_PATH}",
                now=now_dt,
                lookup=_TxDeviceProofLookup(tx),
                replay_store=tx.jti,
                expected_session_id=session_id,
                iat_window_seconds=self.settings.proof_iat_window_seconds,
                expected_challenge_hash=hash_challenge(challenge),
                consume_challenge=consume,
                challenge_purpose="device_proof",
            )
            if result.error_code == "auth_unavailable":
                raise AuthUnavailable
            if not result.ok or not consumed:
                return False
            if (
                result.device is None
                or result.device.id != device_id
                or result.device_key is None
                or result.device_key.device_id != device_id
            ):
                return False
            interval = self.settings.activity_write_interval_seconds
            await tx.sessions.record_proof(
                session_id, now=now_dt, min_interval_seconds=interval
            )
            await tx.devices.record_device_proof(
                device_id, now=now_dt, min_interval_seconds=interval
            )
            await tx.devices.record_device_key_use(
                result.device_key.id, now=now_dt, min_interval_seconds=interval
            )
            return True

    async def record_connection_activity(self, session_id: UUID | None) -> None:
        if session_id is None:
            return
        async with self.transaction() as tx:
            await tx.sessions.record_activity(
                session_id,
                now=utc_now(),
                min_interval_seconds=self.settings.activity_write_interval_seconds,
            )

    async def effective_absolute_expires_at(
        self,
        tx: NormalizedAuthTx,
        *,
        issued_at: datetime,
        binding_level: int,
        device_id: UUID | None,
        stored_absolute_expires_at: datetime,
        now_dt: datetime,
    ) -> datetime:
        """Evaluate absolute expiry with current settings without rewriting the row."""
        absolute = stored_absolute_expires_at
        configured = issued_at + timedelta(
            seconds=self.session_absolute_seconds(binding_level)
        )
        absolute = min(absolute, configured)
        if binding_level >= 1 and device_id is not None:
            device = await tx.devices.get_device(device_id)
            if (
                device is not None
                and is_device_trust_active(device, now=now_dt)
                and device.trust_expires_at is not None
            ):
                absolute = min(absolute, device.trust_expires_at)
        return absolute

    async def resolve_session(
        self,
        tx: NormalizedAuthTx,
        request: Request | WebSocket,
        now_dt: datetime,
        *,
        enforce_device_proof: bool = True,
        revalidate: bool = False,
    ) -> TokenSessionView:
        view = await tx.sessions.find_token(digest(request.cookies.get(COOKIE, "")))
        if view is None:
            raise AuthFailure(401, "session_missing")
        if view.revoked_at is not None or view.token_revoked_at is not None:
            raise AuthFailure(401, "session_revoked")
        if enforce_device_proof and view.binding_level >= 1:
            if view.device_id is None:
                raise AuthFailure(401, "device_proof_invalid")
            device = await tx.devices.get_device(view.device_id)
            if device is not None:
                if device.revoked_at is not None or device.trust_state == "revoked":
                    raise AuthFailure(401, "device_revoked")
                if not is_device_trust_active(device, now=now_dt):
                    raise AuthFailure(401, "device_trust_expired")
        absolute = await self.effective_absolute_expires_at(
            tx,
            issued_at=view.issued_at,
            binding_level=view.binding_level,
            device_id=view.device_id,
            stored_absolute_expires_at=view.absolute_expires_at,
            now_dt=now_dt,
        )
        if now_dt >= absolute:
            raise AuthFailure(401, "session_expired")
        idle_seconds = self.session_idle_seconds(view.binding_level)
        if view.last_activity_at + timedelta(seconds=idle_seconds) <= now_dt:
            raise AuthFailure(401, "session_idle_expired")
        allowed, _is_grace = is_token_valid_for_auth(
            view, now=now_dt, idle_seconds=idle_seconds
        )
        if not allowed:
            raise AuthFailure(401, "session_revoked")
        # Request logs attach the authenticated session/device row identifiers
        # (never tokens) for frontend requests, including denied ones.
        request.state.auth_session_id = view.session_id
        request.state.auth_device_id = view.device_id
        if enforce_device_proof and view.binding_level >= 1:
            await self.enforce_device_proof(
                tx, view, request, now_dt, revalidate=revalidate
            )
        return view

    def require_current_token(self, view: TokenSessionView) -> None:
        if view.retired_at is not None:
            raise AuthFailure(401, "session_revoked")

    def is_uv_fresh(self, view: TokenSessionView, now_dt: datetime) -> bool:
        return view.last_verified_at is not None and (
            now_dt - view.last_verified_at
            < timedelta(seconds=self.settings.reauth_seconds)
        )

    def require_step_up(
        self,
        action: str,
        session: TokenSessionView,
        now_dt: datetime,
    ) -> None:
        """Enforce the #483 sensitive-action UV policy registry."""
        if action not in SENSITIVE_ACTIONS:
            return
        if not self.is_uv_fresh(session, now_dt):
            raise AuthFailure(
                SENSITIVE_ACTION_STATUS.get(action, 401), "step_up_required"
            )

    async def enforce_device_proof(
        self,
        tx: NormalizedAuthTx,
        session: TokenSessionView,
        request: Request | WebSocket,
        now_dt: datetime,
        *,
        revalidate: bool = False,
    ) -> None:
        """Require a valid ``X-PDA-Device-Proof`` for Device-bound sessions."""
        if session.binding_level < 1:
            return
        proof = request.headers.get(DEVICE_PROOF_HEADER)
        if not isinstance(proof, str) or not proof.strip():
            raise AuthFailure(401, "device_proof_required")
        device: DeviceRecord | None = None
        if session.device_id is not None:
            device = await tx.devices.get_device(session.device_id)
        if device is None:
            raise AuthFailure(401, "device_proof_invalid")
        if device.revoked_at is not None or device.trust_state == "revoked":
            raise AuthFailure(401, "device_revoked")
        if not is_device_trust_active(device, now=now_dt):
            raise AuthFailure(401, "device_trust_expired")

        verified = getattr(request.state, "_verified_device_proof", None)
        if (
            isinstance(verified, tuple)
            and len(verified) == 4
            and verified[0] == digest(proof)
            and verified[1] == session.session_id
            and verified[2] == session.device_id
        ):
            # This exact proof was already verified on this Request/WebSocket.
            # Re-check live device key state, but never record the single-use
            # ``jti`` twice for one request/connection.
            key_id = verified[3]
            key = (
                await tx.devices.get_device_key_by_key_id(key_id)
                if isinstance(key_id, str)
                else None
            )
            if (
                key is None
                or key.key_id != key_id
                or key.device_id != device.id
                or key.revoked_at is not None
                or (key.expires_at is not None and key.expires_at <= now_dt)
            ):
                raise AuthFailure(401, "device_proof_invalid")
            if not revalidate:
                interval = self.settings.activity_write_interval_seconds
                await tx.sessions.record_proof(
                    session.session_id, now=now_dt, min_interval_seconds=interval
                )
                await tx.devices.record_device_proof(
                    device.id, now=now_dt, min_interval_seconds=interval
                )
                await tx.devices.record_device_key_use(
                    key.id, now=now_dt, min_interval_seconds=interval
                )
            return

        async def audit_denied(record: DeviceProofAuditRecord) -> None:
            if record.outcome != "denied":
                return
            await tx.append_audit(
                AuthAuditRecord(
                    event="device_proof",
                    outcome="denied",
                    trace_id=request_trace_id(request),
                    occurred_at=record.occurred_at,
                    actor_id=session.owner_id,
                    session_id=session.session_id,
                    target_id=(
                        f"device:{session.device_id}" if session.device_id else None
                    ),
                    status_code=401,
                    error_code=record.error_code or "device_proof_invalid",
                    device_id=record.device_id or session.device_id,
                    key_id=record.key_id,
                    reason=record.reason,
                )
            )

        result = await verify_device_proof(
            proof=proof,
            expected_aud=self.settings.origin,
            expected_htm=_request_method(request),
            expected_htu=canonical_uri(request),
            now=now_dt,
            lookup=_TxDeviceProofLookup(tx),
            replay_store=tx.jti,
            expected_session_id=session.session_id,
            iat_window_seconds=self.settings.proof_iat_window_seconds,
            audit=audit_denied,
        )
        if not result.ok:
            if result.error_code == "auth_unavailable":
                raise AuthUnavailable
            raise AuthFailure(401, result.error_code or "device_proof_invalid")
        if result.device_key is not None and session.device_id is not None:
            request.state._verified_device_proof = (
                digest(proof),
                session.session_id,
                session.device_id,
                result.device_key.key_id,
            )
        if not revalidate:
            interval = self.settings.activity_write_interval_seconds
            await tx.sessions.record_proof(
                session.session_id, now=now_dt, min_interval_seconds=interval
            )
            if result.device is not None:
                await tx.devices.record_device_proof(
                    result.device.id, now=now_dt, min_interval_seconds=interval
                )
            if result.device_key is not None:
                await tx.devices.record_device_key_use(
                    result.device_key.id, now=now_dt, min_interval_seconds=interval
                )

    async def audit_context(
        self,
        tx: NormalizedAuthTx,
        request: Request | WebSocket,
        now_dt: datetime,
    ) -> tuple[UUID | None, UUID | None]:
        presented = await tx.sessions.find_token(
            digest(request.cookies.get(COOKIE, ""))
        )
        try:
            await self.resolve_session(tx, request, now_dt, enforce_device_proof=False)
            owner = await tx.devices.get_owner()
            actor_id = owner.id if owner is not None else None
        except HTTPException:
            actor_id = None
        return actor_id, presented.session_id if presented else None

    async def audit_record(
        self,
        tx: NormalizedAuthTx,
        request: Request | WebSocket,
        action: str,
        now_dt: datetime,
        failure: HTTPException | None = None,
        *,
        body: dict | None = None,
        context: tuple[UUID | None, UUID | None] | None = None,
    ) -> AuthAuditRecord:
        if context is None:
            context = await self.audit_context(tx, request, now_dt)
        actor_id, session_id = context
        owner = await tx.devices.get_owner()
        owner_id = owner.id if owner is not None else None
        if failure is None and action in (
            "complete",
            "recover",
            "device-proof-complete",
        ):
            actor_id = owner_id
        target = f"owner:{owner_id}" if owner_id else None
        requested_device_id: UUID | None = None
        if action in ("device-rename", "revoke-device"):
            try:
                requested_device_id = UUID(str((body or {}).get("id", "")))
            except ValueError:
                requested_device_id = None
            target = (
                f"device:{requested_device_id}"
                if requested_device_id is not None
                else None
            )
        if action in ("logout", "rotate", "reauth-options") and session_id:
            target = f"session:{session_id}"
        if action == "revoke-session":
            try:
                target = f"session:{UUID(str((body or {}).get('id', '')))}"
            except ValueError:
                target = None
        if action == "revoke-credential":
            identifier = (body or {}).get("id")
            if isinstance(identifier, str):
                credential = await tx.credentials.get_credential_by_credential_id(
                    identifier
                )
                target = (
                    f"credential:{digest(identifier)}"
                    if credential is not None
                    else None
                )
            else:
                target = None
        error_code = (
            None
            if failure is None
            else getattr(
                failure,
                "code",
                {
                    401: "authentication_rejected",
                    403: "authorization_rejected",
                    404: "not_found",
                    409: "conflict",
                    422: "invalid_request",
                    429: "rate_limited",
                }.get(failure.status_code, "request_rejected"),
            )
        )
        device_id = None
        key_id = None
        assurance_level = None
        if action == "device-register" and failure is None:
            raw_device_id = getattr(request.state, "device_register_device_id", None)
            if isinstance(raw_device_id, UUID):
                device_id = raw_device_id
                target = f"device:{device_id}"
            raw_key_id = getattr(request.state, "device_register_key_id", None)
            if isinstance(raw_key_id, str):
                key_id = raw_key_id
            raw_assurance = getattr(
                request.state, "device_register_assurance_level", None
            )
            if isinstance(raw_assurance, int):
                assurance_level = raw_assurance
        if action == "device-proof-complete" and failure is None:
            raw_device_id = getattr(
                request.state, "device_proof_complete_device_id", None
            )
            if isinstance(raw_device_id, UUID):
                device_id = raw_device_id
                target = f"device:{device_id}"
            raw_key_id = getattr(request.state, "device_proof_complete_key_id", None)
            if isinstance(raw_key_id, str):
                key_id = raw_key_id
            raw_assurance = getattr(
                request.state, "device_proof_complete_assurance_level", None
            )
            if isinstance(raw_assurance, int):
                assurance_level = raw_assurance
        if action in (
            "device-rename",
            "revoke-device",
            "device-retrust",
            "device-key-rotate",
            "device-key-rotate-options",
        ):
            state_device_id = getattr(request.state, "device_action_device_id", None)
            if isinstance(state_device_id, UUID):
                requested_device_id = state_device_id
            if requested_device_id is not None:
                device_id = requested_device_id
                target = f"device:{device_id}"
            raw_key_id = getattr(request.state, "device_action_key_id", None)
            if isinstance(raw_key_id, str):
                key_id = raw_key_id
            raw_assurance = getattr(
                request.state, "device_action_assurance_level", None
            )
            if isinstance(raw_assurance, int):
                assurance_level = raw_assurance
        return AuthAuditRecord(
            event=action
            if action in ACTIONS
            or action in ("session_access", "disabled_access", "request_boundary")
            else "unknown",
            outcome="denied" if failure else "ok",
            trace_id=request_trace_id(request),
            occurred_at=now_dt,
            actor_id=actor_id,
            session_id=session_id,
            target_id=target,
            status_code=failure.status_code if failure else 200,
            error_code=error_code,
            device_id=device_id,
            key_id=key_id,
            assurance_level=assurance_level,
        )

    def _bridge_audit_record(
        self, audit: AuthAuditRecord, request: Request | WebSocket
    ) -> AuditRecord:
        actor_scope = f"owner:{audit.actor_id}" if audit.actor_id else "anonymous"
        return auth_audit_record(
            action=audit.event,
            actor_scope=actor_scope,
            object_ref=audit.target_id or "auth:request",
            outcome=audit.outcome,
            reason=audit.error_code,
            trace_id=str(audit.trace_id),
            request_id=normalize_trace_id(
                getattr(request.state, "request_id", None)
            ),
            policy_version=AUTH_POLICY_VERSION,
            metadata={"status_code": audit.status_code},
        )

    async def _record_auth_audit(
        self,
        tx: NormalizedAuthTx,
        audit: AuthAuditRecord,
        request: Request | WebSocket,
        *,
        denied: bool,
    ) -> AuditBridgeResult:
        record = self._bridge_audit_record(audit, request)

        def write(_record: AuditRecord) -> str:
            return record.event_id

        result = self.audit_bridge.record_in_transaction(
            record, write=write, denied=denied
        )
        if not result.committed:
            return result
        try:
            await tx.append_audit(audit)
        except AuthUnavailable:
            _emit_auth_audit_write_failed(
                action=audit.event,
                denied=denied,
                request=request,
                trace_id=audit.trace_id,
                stage="append_audit",
            )
            return AuditBridgeResult(record=record, committed=False)
        return result

    def _emit_committed_audits(self, records: list[AuditRecord]) -> None:
        for record in records:
            self.audit_bridge.emit_committed(record)

    async def record_rejection(
        self, request: Request | WebSocket, action: str, failure: HTTPException
    ) -> None:
        committed: list[AuditRecord] = []
        try:
            async with self.transaction() as tx:
                audit = await self.audit_record(
                    tx, request, action, utc_now(), failure
                )
                result = await self._record_auth_audit(
                    tx, audit, request, denied=True
                )
                if result.committed:
                    committed.append(result.record)
        except AuthUnavailable:
            # The request is already denied. Preserve that denial if durable
            # auditing is down, and emit only bounded, nonsecret metadata.
            logger.warning(
                "auth_rejection_audit_unavailable status=%s", failure.status_code
            )
            _emit_auth_audit_write_failed(
                action=action,
                denied=True,
                request=request,
                stage="transaction",
            )
            return
        self._emit_committed_audits(committed)

    async def check_rate(
        self,
        tx: NormalizedAuthTx,
        bucket: str,
        now_dt: datetime,
        *,
        limit: int | None = None,
        window: int | None = None,
    ) -> None:
        effective_limit = self.settings.attempt_limit if limit is None else limit
        effective_window = self.settings.attempt_window if window is None else window
        count = await tx.credentials.count_attempts(
            bucket_hash=digest(bucket),
            now=now_dt,
            window_seconds=effective_window,
        )
        if count >= effective_limit:
            raise AuthFailure(429, "rate_limited")

    async def record_rate_attempt(
        self, tx: NormalizedAuthTx, bucket: str, now_dt: datetime
    ) -> None:
        await tx.credentials.record_attempt(bucket_hash=digest(bucket), now=now_dt)

    async def consume_rate(
        self,
        tx: NormalizedAuthTx,
        bucket: str,
        now_dt: datetime,
        *,
        limit: int | None = None,
        window: int | None = None,
    ) -> None:
        effective_limit = self.settings.attempt_limit if limit is None else limit
        effective_window = self.settings.attempt_window if window is None else window
        allowed = await tx.credentials.try_record_attempt(
            bucket_hash=digest(bucket),
            now=now_dt,
            limit=effective_limit,
            window_seconds=effective_window,
        )
        if not allowed:
            raise AuthFailure(429, "rate_limited")

    async def authorize(
        self,
        request: Request | WebSocket,
        *,
        revalidate: bool = False,
        purpose: Literal["api", "tool"] = "api",
        record_user_activity: bool | None = None,
    ) -> UUID:
        mutation = isinstance(request, WebSocket) or request.method not in (
            "GET",
            "HEAD",
        )
        activity = (
            record_user_activity
            if record_user_activity is not None
            else (not revalidate and is_user_activity_request(request))
        )
        try:
            self.boundary(request, mutation=mutation)
        except HTTPException as exc:
            await self.record_rejection(request, "request_boundary", exc)
            raise
        failure = None
        owner_id = None
        action_name = (
            "disabled_access"
            if self.settings.mode == "disabled"
            else "session_access"
        )
        pending_audits: list[AuditRecord] = []
        try:
            async with self.transaction() as tx:
                now_dt = utc_now()
                context = await self.audit_context(tx, request, now_dt)
                try:
                    owner = await tx.devices.get_owner()
                    if owner is None:
                        raise HTTPException(401)
                    if self.settings.mode == "disabled":
                        if not revalidate and purpose == "api":
                            await self.consume_rate(
                                tx,
                                f"api:disabled:{owner.id}",
                                now_dt,
                                limit=self.settings.api_limit,
                                window=self.settings.api_window,
                            )
                    else:
                        session = await self.resolve_session(
                            tx, request, now_dt, revalidate=revalidate
                        )
                        if session.recovery:
                            raise HTTPException(401)
                        if mutation and not isinstance(request, WebSocket):
                            self.csrf(session, request)
                        if not isinstance(request, WebSocket):
                            policy = sensitive_route_policy(
                                request.method, request.url.path
                            )
                            if (
                                policy is not None
                                and not self.is_uv_fresh(session, now_dt)
                            ):
                                raise AuthFailure(403, "step_up_required")
                        if activity:
                            await tx.sessions.record_activity(
                                session.session_id,
                                now=now_dt,
                                min_interval_seconds=(
                                    self.settings.activity_write_interval_seconds
                                ),
                            )
                    owner_id = owner.id
                except HTTPException as exc:
                    failure = exc
                if failure is not None or (
                    not revalidate and self.settings.mode == "disabled"
                ):
                    audit = await self.audit_record(
                        tx,
                        request,
                        action_name,
                        now_dt,
                        failure,
                        context=context,
                    )
                    audit_result = await self._record_auth_audit(
                        tx, audit, request, denied=failure is not None
                    )
                    if audit_result.committed:
                        pending_audits.append(audit_result.record)
                    elif failure is None:
                        raise AuthUnavailable
        except AuthUnavailable:
            if failure is not None:
                _emit_auth_audit_write_failed(
                    action=action_name,
                    denied=True,
                    request=request,
                    stage="transaction",
                )
                raise failure from None
            raise
        self._emit_committed_audits(pending_audits)
        if failure:
            raise failure
        if owner_id is None:
            raise HTTPException(401)
        return owner_id

    def csrf(self, session: TokenSessionView, request: Request) -> None:
        if not secrets.compare_digest(
            session.csrf_hash, digest(request.headers.get("x-csrf-token", ""))
        ):
            raise AuthFailure(403, "csrf_rejected")

    def set_session_cookies(
        self,
        response: Response,
        token: str,
        csrf: str,
        absolute_expires_at: datetime,
        now_dt: datetime,
    ) -> None:
        max_age = max(0, int((absolute_expires_at - now_dt).total_seconds()))
        response.set_cookie(
            COOKIE,
            token,
            max_age=max_age,
            secure=True,
            httponly=True,
            samesite="strict",
        )
        response.set_cookie(
            CSRF,
            csrf,
            max_age=max_age,
            secure=True,
            httponly=False,
            samesite="strict",
        )

    async def issue_session(
        self,
        tx: NormalizedAuthTx,
        response: Response,
        now_dt: datetime,
        owner_id: UUID,
        credential_id: UUID | None,
        *,
        recovery: bool = False,
        expires_at: datetime | None = None,
        verified_at: datetime | None = None,
        device_id: UUID | None = None,
        binding_level: int = 0,
        auth_method: AuthMethod | None = None,
    ) -> UUID:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        if expires_at is not None:
            absolute = expires_at
        elif recovery:
            absolute = now_dt + timedelta(seconds=self.settings.reauth_seconds)
        else:
            absolute = now_dt + timedelta(
                seconds=self.session_absolute_seconds(binding_level)
            )
            if binding_level >= 1 and device_id is not None:
                device = await tx.devices.get_device(device_id)
                if (
                    device is not None
                    and device.trust_expires_at is not None
                    and device.trust_expires_at < absolute
                ):
                    absolute = device.trust_expires_at
        session_id = uuid4()
        resolved_auth_method: AuthMethod = auth_method or (
            "recovery" if recovery else "passkey"
        )
        await tx.sessions.create_session(
            session=NewSession(
                id=session_id,
                owner_id=owner_id,
                auth_method=resolved_auth_method,
                issued_at=now_dt,
                last_activity_at=now_dt,
                absolute_expires_at=absolute,
                initial_credential_id=credential_id,
                device_id=device_id,
                binding_level=binding_level,
                recovery=recovery,
                last_verified_at=verified_at,
            ),
            token=NewSessionToken(
                id=uuid4(),
                token_hash=digest(token),
                csrf_hash=digest(csrf),
                issued_at=now_dt,
            ),
        )
        self.set_session_cookies(response, token, csrf, absolute, now_dt)
        return session_id

    async def rotate_session(
        self,
        tx: NormalizedAuthTx,
        request: Request,
        response: Response,
        session: TokenSessionView,
        now_dt: datetime,
        *,
        mark_verified: bool = False,
    ) -> None:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        rotated = await tx.sessions.rotate_token(
            session_id=session.session_id,
            old_token_hash=digest(request.cookies.get(COOKIE, "")),
            new=NewSessionToken(
                id=uuid4(),
                token_hash=digest(token),
                csrf_hash=digest(csrf),
                issued_at=now_dt,
            ),
            now=now_dt,
            grace_expires_at=now_dt
            + timedelta(seconds=self.settings.token_grace_seconds),
        )
        if not rotated:
            raise HTTPException(401)
        if mark_verified:
            verified = await tx.sessions.mark_verified(
                session.session_id, verified_at=now_dt, now=now_dt
            )
            if not verified:
                raise HTTPException(401)
        absolute = await self.effective_absolute_expires_at(
            tx,
            issued_at=session.issued_at,
            binding_level=session.binding_level,
            device_id=session.device_id,
            stored_absolute_expires_at=session.absolute_expires_at,
            now_dt=now_dt,
        )
        self.set_session_cookies(response, token, csrf, absolute, now_dt)

    async def bootstrap(self, token: str, expires: float) -> None:
        if len(token) < 40 or expires <= time.time():
            raise ValueError("Fresh random setup token required")
        now_dt = utc_now()
        async with self.transaction() as tx:
            if await tx.devices.get_owner() is not None or (
                await tx.credentials.has_active_setup_token(now=now_dt)
            ):
                raise ValueError("Setup already initialized")
            await tx.credentials.invalidate_challenges(now=now_dt, all_challenges=True)
            replaced = await tx.credentials.replace_setup_token(
                token_hash=digest(token),
                expires_at=datetime.fromtimestamp(expires, tz=UTC),
                now=now_dt,
            )
            if not replaced:
                raise ValueError("Setup already initialized")

    async def issue_setup_token(self, token: str, expires: float) -> None:
        """Publish the pending setup token on startup while no owner is registered."""
        if len(token) < 40 or expires <= time.time():
            raise ValueError("Fresh random setup token required")
        now_dt = utc_now()
        async with self.transaction() as tx:
            if await tx.devices.get_owner() is not None:
                raise ValueError("Owner already registered")
            await tx.credentials.invalidate_challenges(now=now_dt, all_challenges=True)
            replaced = await tx.credentials.replace_setup_token(
                token_hash=digest(token),
                expires_at=datetime.fromtimestamp(expires, tz=UTC),
                now=now_dt,
            )
            if not replaced:
                raise ValueError("Owner already registered")


def request_trace_id(request: Request | WebSocket) -> UUID:
    value = getattr(request.state, "trace_id", None)
    return value if isinstance(value, UUID) else uuid4()


def delete_session_cookies(response: Response) -> None:
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
    response.delete_cookie(CSRF, secure=True, samesite="strict")


def install_auth(
    app: FastAPI,
    settings: AuthSettings,
    store: NormalizedAuthStoreProtocol | None = None,
) -> AuthService:
    service = AuthService(settings, store)
    app.state.auth = service
    if settings.mode == "disabled":
        logger.warning(
            "Application authentication explicitly DISABLED; protect ingress. Tool DENY, scope and activation policies remain enforced."
        )

    @app.exception_handler(AuthUnavailable)
    async def unavailable(request: Request, _exc: AuthUnavailable):
        locale = current_locale(request.app)
        return JSONResponse(
            {
                "code": "auth_unavailable",
                "message": translate_server_message("auth_storage_unavailable", locale),
            },
            status_code=503,
        )

    @app.exception_handler(AuthFailure)
    async def auth_failure(request: Request, exc: AuthFailure):
        locale = current_locale(request.app)
        key = exc.code if exc.code in AUTH_ERROR_MESSAGES else "auth_generic_error"
        response = JSONResponse(
            {
                "code": exc.code,
                "message": translate_server_message(key, locale),
                "trace_id": str(request_trace_id(request)),
            },
            status_code=exc.status_code,
        )
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.get("/api/v1/auth/status")
    async def status(request: Request):
        try:
            service.boundary(request)
        except HTTPException as exc:
            await service.record_rejection(request, "request_boundary", exc)
            raise
        async with service.transaction() as tx:
            owner = await tx.devices.get_owner()
            authenticated = False
            recovery_pending = False
            session: TokenSessionView | None = None
            now_dt = utc_now()
            try:
                session = await service.resolve_session(
                    tx, request, now_dt, enforce_device_proof=False
                )
                authenticated = not session.recovery
                recovery_pending = session.recovery
            except HTTPException:
                session = None
            payload = {
                "mode": settings.mode,
                "setup_pending": owner is None,
                "authenticated": authenticated,
                "recovery_pending": recovery_pending,
                "existing_passkeys_revoked": recovery_pending,
                "warning": translate_server_message(
                    "auth_disabled_warning", current_locale(request.app)
                )
                if settings.mode == "disabled"
                else None,
            }
            if authenticated and session is not None:
                device = (
                    await tx.devices.get_device(session.device_id)
                    if session.device_id is not None
                    else None
                )
                device_key_state = "none"
                if session.binding_level >= 1:
                    if device is None:
                        device_key_state = "missing"
                    else:
                        keys = await tx.devices.list_device_keys(device.id)
                        device_key_state = _device_key_state(keys, now_dt)
                payload.update(
                    {
                        "device_trusted": bool(
                            session.device_id is not None
                            and device is not None
                            and is_device_trust_active(device, now=now_dt)
                        ),
                        "assurance_level": session.binding_level,
                        "step_up_required": not service.is_uv_fresh(session, now_dt),
                        "device_key_state": device_key_state,
                        "device_id": (
                            str(session.device_id)
                            if session.device_id is not None
                            else None
                        ),
                        "session_id": str(session.session_id),
                    }
                )
            return payload

    @app.get("/api/v1/auth/devices")
    async def devices(request: Request):
        try:
            service.boundary(request)
        except HTTPException as exc:
            await service.record_rejection(request, "request_boundary", exc)
            raise
        async with service.transaction() as tx:
            now_dt = utc_now()
            owner = await tx.devices.get_owner()
            if owner is None:
                raise HTTPException(401)
            session = await service.resolve_session(tx, request, now_dt)
            if session.recovery:
                raise HTTPException(401)
            items = []
            for device in await tx.devices.list_devices(owner.id):
                keys = await tx.devices.list_device_keys(device.id)
                items.append(
                    {
                        "id": str(device.id),
                        "name": device.name,
                        "client_type": device.client_type,
                        "trust_state": device.trust_state,
                        "assurance_level": device.assurance_level,
                        "trust_established_at": _iso_timestamp(
                            device.trust_established_at
                        ),
                        "trust_expires_at": _iso_timestamp(device.trust_expires_at),
                        "created_at": _iso_timestamp(device.created_at),
                        "last_seen_at": _iso_timestamp(device.last_seen_at),
                        "last_proof_at": _iso_timestamp(device.last_proof_at),
                        "revoked_at": _iso_timestamp(device.revoked_at),
                        "key_state": _device_key_state(keys, now_dt),
                        "current": (
                            session.device_id is not None
                            and device.id == session.device_id
                        ),
                    }
                )
            return {"devices": items}

    async def command(action: str, request: Request, response: Response):
        # Kept within one transaction so failed attempts and consumed challenges
        # also commit. Errors are raised only after the durable audit is saved.
        if action == "device-proof/complete":
            action = "device-proof-complete"
        try:
            service.boundary(request, mutation=True)
        except HTTPException as exc:
            await service.record_rejection(request, "request_boundary", exc)
            raise
        try:
            content = bytearray()
            async for chunk in request.stream():
                if len(content) + len(chunk) > 32768:
                    failure = AuthFailure(422, "request_too_large")
                    await service.record_rejection(request, action, failure)
                    raise failure
                content.extend(chunk)
            body = json.loads(content)
        except ValueError:
            failure = AuthFailure(422, "invalid_json")
            await service.record_rejection(request, action, failure)
            raise failure from None
        if not isinstance(body, dict):
            failure = AuthFailure(422, "invalid_request")
            await service.record_rejection(request, action, failure)
            raise failure
        result = {}
        failure = None
        pending_audits: list[AuditRecord] = []
        try:
            async with service.transaction() as tx:
                now_dt = utc_now()
                context = await service.audit_context(tx, request, now_dt)
                try:
                    await service.check_rate(tx, "auth", now_dt)
                    result = await dispatch(
                        service, tx, action, body, request, response, now_dt
                    )
                except HTTPException as exc:
                    failure = exc
                except (ValueError, KeyError, TypeError) as exc:
                    failure = AuthFailure(401, "invalid_credential")
                    del exc
                if failure is not None and failure.status_code != 429:
                    await service.record_rate_attempt(tx, "auth", now_dt)
                audit = await service.audit_record(
                    tx, request, action, now_dt, failure, body=body, context=context
                )
                audit_result = await service._record_auth_audit(
                    tx, audit, request, denied=failure is not None
                )
                if audit_result.committed:
                    pending_audits.append(audit_result.record)
                elif failure is None:
                    raise AuthUnavailable
        except AuthUnavailable:
            service.clear_pending_revocations()
            if failure is not None:
                _emit_auth_audit_write_failed(
                    action=action,
                    denied=True,
                    request=request,
                    stage="transaction",
                )
                raise failure from None
            raise
        except BaseException:
            service.clear_pending_revocations()
            raise
        service.flush_pending_revocations()
        service._emit_committed_audits(pending_audits)
        if failure:
            raise failure
        return result

    @app.post("/api/v1/auth/device-proof/complete")
    async def command_device_proof_complete(request: Request, response: Response):
        return await command("device-proof-complete", request, response)

    @app.post("/api/v1/auth/{action}")
    async def command_action(action: str, request: Request, response: Response):
        return await command(action, request, response)

    from pda_api.tools import install_tools

    install_tools(app, service)
    return service


ACTIONS = {
    "setup-options",
    "login-options",
    "register-options",
    "reauth-options",
    "device-register-options",
    "device-register",
    "device-proof-options",
    "device-proof-complete",
    "device-proof/complete",
    "device-rename",
    "revoke-device",
    "device-retrust",
    "device-key-rotate-options",
    "device-key-rotate",
    "connection-ticket",
    "complete",
    "recover",
    "sessions",
    "credentials",
    "revoke-session",
    "revoke-all",
    "revoke-credential",
    "recovery-codes",
    "rotate",
    "logout",
}

# #461/#483 confirmed sensitive operations. Device Proof never replaces the
# recent WebAuthn UV required by these actions.
SENSITIVE_ACTIONS: frozenset[str] = frozenset(
    {
        "register-options",
        "revoke-credential",
        "device-register-options",
        "device-register",
        "device-retrust",
        "revoke-device",
        "revoke-session",
        "revoke-all",
        "recovery-codes",
    }
)

SENSITIVE_ACTION_STATUS: dict[str, int] = {
    "device-register-options": 403,
    "device-register": 403,
}


@dataclass(frozen=True, slots=True)
class SensitiveRoutePolicy:
    """Server-side classification of one sensitive operation."""

    method: str
    path: str
    category: str
    action: str | None = None


# Auth actions are dispatched by POST /api/v1/auth/{action}; every other
# entry classifies a concrete API route that must require recent UV when it
# runs through AuthService.authorize. OIDC connection changes are excluded
# from the #461/#483 scope.
SENSITIVE_ROUTE_POLICIES: tuple[SensitiveRoutePolicy, ...] = (
    SensitiveRoutePolicy(
        "POST", "/api/v1/auth/{action}", "passkey_registration", "register-options"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/auth/{action}", "passkey_revocation", "revoke-credential"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/auth/{action}", "device_registration", "device-register-options"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/auth/{action}", "device_registration", "device-register"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/auth/{action}", "device_trust", "device-retrust"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/auth/{action}", "device_revocation", "revoke-device"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/auth/{action}", "session_revocation", "revoke-session"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/auth/{action}", "session_revocation", "revoke-all"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/auth/{action}", "recovery_codes", "recovery-codes"
    ),
    SensitiveRoutePolicy("POST", "/api/v1/providers", "provider_secret_management"),
    SensitiveRoutePolicy(
        "PATCH", "/api/v1/providers/{provider_id}", "provider_secret_management"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/providers/{provider_id}/test", "provider_secret_management"
    ),
    SensitiveRoutePolicy(
        "POST",
        "/api/v1/providers/{provider_id}/slot/release",
        "provider_secret_management",
    ),
    SensitiveRoutePolicy(
        "DELETE", "/api/v1/providers/{provider_id}", "destructive_deletion"
    ),
    SensitiveRoutePolicy("POST", "/api/v1/integrations", "external_credential_management"),
    SensitiveRoutePolicy(
        "PATCH",
        "/api/v1/integrations/{integration_id}",
        "external_credential_management",
    ),
    SensitiveRoutePolicy(
        "POST",
        "/api/v1/integrations/{integration_id}/refresh",
        "external_credential_management",
    ),
    SensitiveRoutePolicy(
        "POST",
        "/api/v1/integrations/{integration_id}/oauth/authorize",
        "external_credential_management",
    ),
    SensitiveRoutePolicy(
        "DELETE", "/api/v1/integrations/{integration_id}", "destructive_deletion"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/mail/accounts", "external_credential_management"
    ),
    SensitiveRoutePolicy(
        "PATCH",
        "/api/v1/mail/accounts/{account_id}",
        "external_credential_management",
    ),
    SensitiveRoutePolicy(
        "DELETE", "/api/v1/mail/accounts/{account_id}", "destructive_deletion"
    ),
    SensitiveRoutePolicy("POST", "/api/v1/mail/allowlist", "security_boundary"),
    SensitiveRoutePolicy("DELETE", "/api/v1/mail/allowlist", "security_boundary"),
    SensitiveRoutePolicy(
        "PUT",
        "/api/v1/settings/notifications/channels/{kind}",
        "external_credential_management",
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/push/subscriptions", "external_credential_management"
    ),
    SensitiveRoutePolicy(
        "POST",
        "/api/v1/push/subscriptions/rotate",
        "external_credential_management",
    ),
    SensitiveRoutePolicy("GET", "/api/v1/memories/export", "data_export"),
    SensitiveRoutePolicy(
        "GET",
        "/api/v1/diagnostics/context/streams/{stream_kind}/{stream_id}/export",
        "data_export",
    ),
    SensitiveRoutePolicy(
        "DELETE", "/api/v1/attachments/{attachment_id}", "destructive_deletion"
    ),
    SensitiveRoutePolicy(
        "DELETE",
        "/api/v1/vision/frames/sessions/{capture_session_id}",
        "destructive_deletion",
    ),
    SensitiveRoutePolicy(
        "DELETE", "/api/v1/memories/{memory_id}", "destructive_deletion"
    ),
    SensitiveRoutePolicy(
        "DELETE", "/api/v1/knowledge/documents/{document_id}", "destructive_deletion"
    ),
    SensitiveRoutePolicy(
        "DELETE", "/api/v1/knowledge/targets/{target_id}", "destructive_deletion"
    ),
    SensitiveRoutePolicy(
        "DELETE", "/api/v1/push/subscriptions/{subscription_id}", "destructive_deletion"
    ),
    SensitiveRoutePolicy(
        "DELETE", "/api/v1/diagnostics/context/captures", "destructive_deletion"
    ),
    SensitiveRoutePolicy(
        "DELETE", "/api/v1/conversations/{conversation_id}", "destructive_deletion"
    ),
    SensitiveRoutePolicy("PUT", "/api/v1/settings/retention", "security_boundary"),
    SensitiveRoutePolicy(
        "PUT", "/api/v1/diagnostics/context/settings", "security_boundary"
    ),
    SensitiveRoutePolicy("POST", "/api/v1/setup/server/validate", "security_boundary"),
    SensitiveRoutePolicy("POST", "/api/v1/setup/complete", "security_boundary"),
    SensitiveRoutePolicy(
        "POST", "/api/v1/setup/bootstrap/validate", "security_boundary"
    ),
    SensitiveRoutePolicy(
        "POST", "/api/v1/setup/bootstrap/complete", "security_boundary"
    ),
)


def _route_pattern_matches(pattern: str, path: str) -> bool:
    pattern_parts = pattern.strip("/").split("/")
    path_parts = path.strip("/").split("/")
    if len(pattern_parts) != len(path_parts):
        return False
    for expected, actual in zip(pattern_parts, path_parts, strict=True):
        if expected.startswith("{") and expected.endswith("}"):
            if not actual:
                return False
            continue
        if expected != actual:
            return False
    return True


def sensitive_route_policy(
    method: str, path: str, *, action: str | None = None
) -> SensitiveRoutePolicy | None:
    """Return the policy for a concrete request or a live route template."""
    normalized_method = method.upper()
    normalized_path = path.rstrip("/") or "/"
    for policy in SENSITIVE_ROUTE_POLICIES:
        if policy.method != normalized_method:
            continue
        if policy.action is not None:
            if action != policy.action:
                continue
        elif action is not None:
            continue
        if _route_pattern_matches(policy.path, normalized_path):
            return policy
    return None


AUTHENTICATION_VERIFICATION = {
    "login": UserVerificationRequirement.DISCOURAGED,
    "reauth": UserVerificationRequirement.REQUIRED,
}


async def dispatch(
    service: AuthService,
    tx: NormalizedAuthTx,
    action: str,
    body: dict,
    request: Request,
    response: Response,
    now_dt: datetime,
) -> dict:
    settings = service.settings
    if action not in ACTIONS:
        raise HTTPException(404)
    owner = await tx.devices.get_owner()
    if action == "device-register-options":
        if owner is None:
            raise HTTPException(401)
        device_session = await service.resolve_session(tx, request, now_dt)
        service.require_current_token(device_session)
        if device_session.recovery:
            raise HTTPException(401)
        service.csrf(device_session, request)
        service.require_step_up("device-register-options", device_session, now_dt)
        if (
            await tx.credentials.count_active_challenges(now=now_dt)
            >= MAX_ACTIVE_CHALLENGES
        ):
            raise AuthFailure(429, "rate_limited")
        device_id = uuid4()
        challenge_value = secrets.token_urlsafe(32)
        inserted = await tx.credentials.insert_challenge(
            NewChallenge(
                purpose="device_register",
                challenge_hash=hash_challenge(challenge_value),
                binding_type="session",
                binding_id=str(device_session.session_id),
                created_at=now_dt,
                expires_at=now_dt + timedelta(seconds=settings.challenge_seconds),
                session_id=device_session.session_id,
                device_id=None,
                action_hash=digest("device-register"),
                state={"device_id": str(device_id)},
            )
        )
        if not inserted:
            raise AuthFailure(429, "rate_limited")
        return {
            "challenge": challenge_value,
            "expires_in": settings.challenge_seconds,
            "device_id": str(device_id),
            "session_id": str(device_session.session_id),
        }
    if action == "device-register":
        if owner is None:
            raise HTTPException(401)
        device_session = await service.resolve_session(tx, request, now_dt)
        service.require_current_token(device_session)
        if device_session.recovery:
            raise HTTPException(401)
        service.csrf(device_session, request)
        service.require_step_up("device-register", device_session, now_dt)
        name = body.get("name")
        if not isinstance(name, str) or _contains_control_characters(name):
            raise AuthFailure(422, "invalid_request")
        name = name.strip()
        if not 1 <= len(name) <= 120:
            raise AuthFailure(422, "invalid_request")
        client_type = body.get("client_type")
        if not isinstance(client_type, str) or not 1 <= len(client_type.strip()) <= 64:
            raise AuthFailure(422, "invalid_request")
        client_type = client_type.strip()
        key_id = body.get("key_id")
        if not isinstance(key_id, str) or not 1 <= len(key_id.strip()) <= 128:
            raise AuthFailure(422, "invalid_request")
        key_id = key_id.strip()
        jwk = body.get("public_key_jwk")
        if not isinstance(jwk, dict) or _load_public_key(jwk) is None:
            raise AuthFailure(422, "invalid_request")
        protection = body.get("protection", "software_non_extractable")
        if not isinstance(protection, str) or protection not in DEVICE_PROTECTIONS:
            raise AuthFailure(422, "invalid_request")
        proof = body.get("proof")
        if not isinstance(proof, str) or not proof.strip():
            raise AuthFailure(401, "device_proof_required")
        claims = _proof_payload(proof)
        if claims is None:
            raise AuthFailure(401, "device_proof_invalid")
        challenge_value = claims.get("ch")
        if not isinstance(challenge_value, str) or not challenge_value:
            raise AuthFailure(401, "challenge_invalid")
        try:
            claimed_device_id = UUID(str(claims.get("did", "")))
            claimed_session_id = UUID(str(claims.get("sid", "")))
        except ValueError:
            raise AuthFailure(401, "device_proof_invalid") from None
        challenge_hash = hash_challenge(challenge_value)
        challenge_record = await tx.get_challenge_by_hash(challenge_hash)
        if (
            challenge_record is None
            or challenge_record.consumed_at is not None
            or challenge_record.expires_at <= now_dt
            or challenge_record.purpose != "device_register"
            or challenge_record.binding_type != "session"
            or challenge_record.binding_id != str(device_session.session_id)
            or challenge_record.session_id != device_session.session_id
            or challenge_record.action_hash != digest("device-register")
        ):
            raise AuthFailure(401, "challenge_invalid")
        raw_device_id = challenge_record.state.get("device_id")
        if not isinstance(raw_device_id, str):
            raise AuthFailure(401, "challenge_invalid")
        try:
            new_device_id = UUID(raw_device_id)
        except ValueError:
            raise AuthFailure(401, "challenge_invalid") from None
        if claimed_device_id != new_device_id:
            raise AuthFailure(401, "device_proof_invalid")
        if claimed_session_id != device_session.session_id:
            raise AuthFailure(401, "device_proof_invalid")
        body_device_id = body.get("device_id")
        if body_device_id is not None and str(body_device_id) != str(new_device_id):
            raise AuthFailure(401, "challenge_invalid")
        if await tx.devices.get_device_key_by_key_id(key_id) is not None:
            raise AuthFailure(409, "conflict")
        trust_expires_at = now_dt + timedelta(seconds=settings.device_trust_seconds)
        device_record = DeviceRecord(
            id=new_device_id,
            owner_id=owner.id,
            name=name,
            client_type=client_type,
            assurance_level=1,
            trust_state="trusted",
            trust_established_at=now_dt,
            trust_expires_at=trust_expires_at,
            created_at=now_dt,
            last_seen_at=None,
            last_proof_at=None,
            capabilities={},
            revoked_at=None,
            revoked_reason=None,
            version=1,
        )
        key_record = DeviceKeyRecord(
            id=uuid4(),
            device_id=new_device_id,
            key_id=key_id,
            public_key_jwk=dict(jwk),
            algorithm="ES256",
            protection=protection,
            created_at=now_dt,
            last_used_at=None,
            expires_at=None,
            rotated_from_key_id=None,
            retired_at=None,
            revoked_at=None,
            revoked_reason=None,
        )

        async def registration_audit(record: DeviceProofAuditRecord) -> None:
            if record.outcome != "denied":
                return
            await tx.append_audit(
                AuthAuditRecord(
                    event="device_proof",
                    outcome="denied",
                    trace_id=request_trace_id(request),
                    occurred_at=record.occurred_at,
                    actor_id=owner.id,
                    session_id=device_session.session_id,
                    target_id=f"device:{new_device_id}",
                    status_code=401,
                    error_code=record.error_code or "device_proof_invalid",
                    device_id=new_device_id,
                    key_id=key_id,
                    reason=record.reason,
                )
            )

        consumed = False

        async def consume_registration_challenge(
            context: DeviceProofChallengeContext,
        ) -> bool:
            nonlocal consumed
            if context.device_id != new_device_id:
                return False
            record = await tx.credentials.consume_challenge(
                challenge_hash=challenge_hash,
                purpose="device_register",
                binding_type="session",
                binding_id=str(device_session.session_id),
                session_id=device_session.session_id,
                device_id=None,
                action_hash=digest("device-register"),
                now=now_dt,
            )
            if record is None or record.state.get("device_id") != str(new_device_id):
                return False
            consumed = True
            return True

        result = await verify_device_proof(
            proof=proof,
            expected_aud=settings.origin,
            expected_htm="POST",
            expected_htu=canonical_uri(request),
            now=now_dt,
            lookup=_RegistrationDeviceProofLookup(tx, device_record, key_record),
            replay_store=MemoryJtiReplayStore(),
            expected_session_id=None,
            allow_sessionless=True,
            allow_pending_device=True,
            iat_window_seconds=settings.proof_iat_window_seconds,
            expected_challenge_hash=challenge_hash,
            consume_challenge=consume_registration_challenge,
            challenge_purpose="device_register",
            audit=registration_audit,
        )
        if not result.ok:
            if result.error_code == "auth_unavailable":
                raise AuthUnavailable
            if result.audit_reason in (
                "challenge_rejected",
                "challenge_mismatch",
                "challenge_missing",
            ):
                raise AuthFailure(401, "challenge_invalid")
            raise AuthFailure(401, result.error_code or "device_proof_invalid")
        if not consumed:
            raise AuthFailure(401, "challenge_invalid")
        await tx.devices.insert_device(
            NewDevice(
                id=new_device_id,
                owner_id=owner.id,
                name=name,
                client_type=client_type,
                created_at=now_dt,
                assurance_level=1,
                trust_state="trusted",
                trust_established_at=now_dt,
                trust_expires_at=trust_expires_at,
                capabilities={},
            )
        )
        inserted_key = await tx.devices.insert_device_key(
            NewDeviceKey(
                id=key_record.id,
                device_id=new_device_id,
                key_id=key_id,
                public_key_jwk=dict(jwk),
                created_at=now_dt,
                algorithm="ES256",
                protection=protection,
            )
        )
        if not inserted_key:
            await tx.devices.mark_device_revoked(
                new_device_id, reason="device_key_conflict", now=now_dt
            )
            service._queue_revocation(device_id=new_device_id)
            raise AuthFailure(409, "conflict")
        revoked = await tx.sessions.revoke_session(
            device_session.session_id, reason="device_registered", now=now_dt
        )
        if revoked:
            await tx.devices.append_revocation(
                entity_type="auth_session",
                entity_id=device_session.session_id,
                reason="device_registered",
                actor="owner",
                trace_id=request_trace_id(request),
                now=now_dt,
            )
            service._queue_revocation(session_id=device_session.session_id)
        new_session_id = await service.issue_session(
            tx,
            response,
            now_dt,
            owner.id,
            device_session.initial_credential_id,
            verified_at=device_session.last_verified_at,
            device_id=new_device_id,
            binding_level=1,
        )
        request.state.device_register_device_id = new_device_id
        request.state.device_register_key_id = key_id
        request.state.device_register_assurance_level = 1
        return {
            "ok": True,
            "device_id": str(new_device_id),
            "session_id": str(new_session_id),
            "assurance_level": 1,
            "device_trusted": True,
        }
    if action == "device-proof-options":
        if owner is None:
            raise HTTPException(401)
        raw_cookie = request.cookies.get(COOKIE, "")
        cookie_view = (
            await tx.sessions.find_token(digest(raw_cookie)) if raw_cookie else None
        )
        if cookie_view is not None and (
            cookie_view.revoked_at is not None
            or cookie_view.token_revoked_at is not None
        ):
            raise AuthFailure(401, "session_revoked")
        body_device_id = body.get("device_id")
        body_session_id = body.get("session_id")
        if cookie_view is not None:
            session_id = cookie_view.session_id
            device_id: UUID | None = cookie_view.device_id
            if body_session_id is not None:
                try:
                    if UUID(str(body_session_id)) != session_id:
                        raise AuthFailure(422, "invalid_request")
                except ValueError:
                    raise AuthFailure(422, "invalid_request") from None
            if body_device_id is not None:
                try:
                    if UUID(str(body_device_id)) != device_id:
                        raise AuthFailure(422, "invalid_request")
                except ValueError:
                    raise AuthFailure(422, "invalid_request") from None
        else:
            if body_device_id is None or body_session_id is None:
                raise AuthFailure(401, "session_missing")
            try:
                device_id = UUID(str(body_device_id))
                session_id = UUID(str(body_session_id))
            except ValueError, TypeError:
                raise AuthFailure(422, "invalid_request") from None
        record = await tx.sessions.lock_session(session_id)
        if record is None:
            raise AuthFailure(401, "session_missing")
        if record.revoked_at is not None:
            raise AuthFailure(401, "session_revoked")
        if record.owner_id != owner.id:
            raise AuthFailure(401, "device_proof_invalid")
        if record.recovery or record.binding_level < 1:
            raise AuthFailure(401, "device_proof_invalid")
        if device_id is None or record.device_id != device_id:
            raise AuthFailure(401, "device_proof_invalid")
        device = await tx.devices.get_device(device_id)
        if device is None:
            raise AuthFailure(401, "device_proof_invalid")
        if device.revoked_at is not None or device.trust_state == "revoked":
            raise AuthFailure(401, "device_revoked")
        if not is_device_trust_active(device, now=now_dt):
            raise AuthFailure(401, "device_trust_expired")
        keys = await tx.devices.list_device_keys(device_id)
        if not any(
            key.revoked_at is None
            and key.retired_at is None
            and (key.expires_at is None or key.expires_at > now_dt)
            for key in keys
        ):
            raise AuthFailure(401, "device_proof_invalid")
        if (
            await tx.credentials.count_active_challenges(now=now_dt)
            >= MAX_ACTIVE_CHALLENGES
        ):
            raise AuthFailure(429, "rate_limited")
        challenge_value = secrets.token_urlsafe(32)
        inserted = await tx.credentials.insert_challenge(
            NewChallenge(
                purpose="device_proof",
                challenge_hash=hash_challenge(challenge_value),
                binding_type="device",
                binding_id=str(device_id),
                created_at=now_dt,
                expires_at=now_dt + timedelta(seconds=settings.challenge_seconds),
                session_id=session_id,
                device_id=device_id,
                action_hash=digest("device-proof-complete"),
                state={},
            )
        )
        if not inserted:
            raise AuthFailure(429, "rate_limited")
        return {
            "challenge": challenge_value,
            "device_id": str(device_id),
            "session_id": str(session_id),
            "expires_in": settings.challenge_seconds,
        }
    if action == "device-proof-complete":
        if owner is None:
            raise HTTPException(401)
        raw_device_id = body.get("device_id")
        raw_session_id = body.get("session_id")
        if not isinstance(raw_device_id, str) or not isinstance(raw_session_id, str):
            raise AuthFailure(422, "invalid_request")
        try:
            device_id = UUID(raw_device_id)
            session_id = UUID(raw_session_id)
        except ValueError:
            raise AuthFailure(422, "invalid_request") from None
        challenge_value = body.get("challenge")
        if not isinstance(challenge_value, str) or not challenge_value:
            raise AuthFailure(401, "challenge_invalid")
        proof = body.get("proof")
        if not isinstance(proof, str) or not proof.strip():
            raise AuthFailure(401, "device_proof_required")
        claims = _proof_payload(proof)
        if claims is None:
            raise AuthFailure(401, "device_proof_invalid")
        try:
            claimed_device_id = UUID(str(claims.get("did", "")))
            claimed_session_id = UUID(str(claims.get("sid", "")))
        except ValueError:
            raise AuthFailure(401, "device_proof_invalid") from None
        if claimed_device_id != device_id or claimed_session_id != session_id:
            raise AuthFailure(401, "device_proof_invalid")
        device = await tx.devices.lock_device(device_id)
        if device is None:
            raise AuthFailure(401, "device_proof_invalid")
        if device.revoked_at is not None or device.trust_state == "revoked":
            raise AuthFailure(401, "device_revoked")
        if not is_device_trust_active(device, now=now_dt):
            raise AuthFailure(401, "device_trust_expired")

        async def reissue_audit(record: DeviceProofAuditRecord) -> None:
            if record.outcome != "denied":
                return
            await tx.append_audit(
                AuthAuditRecord(
                    event="device_proof",
                    outcome="denied",
                    trace_id=request_trace_id(request),
                    occurred_at=record.occurred_at,
                    actor_id=owner.id,
                    session_id=session_id,
                    target_id=f"device:{device_id}",
                    status_code=401,
                    error_code=record.error_code or "device_proof_invalid",
                    device_id=record.device_id or device_id,
                    key_id=record.key_id,
                    reason=record.reason,
                )
            )

        consumed_challenge = False

        async def consume_reissue_challenge(
            context: DeviceProofChallengeContext,
        ) -> bool:
            nonlocal consumed_challenge
            if context.device_id != device_id:
                return False
            record = await tx.credentials.consume_challenge(
                challenge_hash=context.challenge_hash,
                purpose="device_proof",
                binding_type="device",
                binding_id=str(device_id),
                session_id=session_id,
                device_id=device_id,
                action_hash=digest("device-proof-complete"),
                now=now_dt,
            )
            if record is None:
                return False
            consumed_challenge = True
            return True

        result = await verify_device_proof(
            proof=proof,
            expected_aud=settings.origin,
            expected_htm="POST",
            expected_htu=canonical_uri(request),
            now=now_dt,
            lookup=_TxDeviceProofLookup(tx),
            replay_store=tx.jti,
            expected_session_id=None,
            allow_sessionless=True,
            allow_grace_key=False,
            iat_window_seconds=settings.proof_iat_window_seconds,
            expected_challenge_hash=hash_challenge(challenge_value),
            consume_challenge=consume_reissue_challenge,
            challenge_purpose="device_proof",
            audit=reissue_audit,
        )
        if not result.ok:
            if result.error_code == "auth_unavailable":
                raise AuthUnavailable
            if result.audit_reason in (
                "challenge_rejected",
                "challenge_mismatch",
                "challenge_missing",
            ):
                raise AuthFailure(401, "challenge_invalid")
            raise AuthFailure(401, result.error_code or "device_proof_invalid")
        if (
            result.device_key is None
            or result.device is None
            or result.device.id != device_id
            or result.device_key.device_id != device_id
        ):
            raise AuthFailure(401, "device_proof_invalid")
        if not consumed_challenge:
            raise AuthFailure(401, "challenge_invalid")
        old_session = await tx.sessions.lock_session(session_id)
        if old_session is None:
            raise AuthFailure(401, "session_missing")
        if old_session.owner_id != owner.id:
            raise AuthFailure(401, "device_proof_invalid")
        if old_session.revoked_at is not None:
            raise AuthFailure(401, "session_revoked")
        if old_session.recovery or old_session.binding_level < 1:
            raise AuthFailure(401, "device_proof_invalid")
        if old_session.device_id != device_id:
            raise AuthFailure(401, "device_proof_invalid")
        revoked = await tx.sessions.revoke_session(
            session_id, reason="device_renewal", now=now_dt
        )
        if revoked:
            await tx.devices.append_revocation(
                entity_type="auth_session",
                entity_id=session_id,
                reason="device_renewal",
                actor="device",
                trace_id=request_trace_id(request),
                now=now_dt,
            )
            service._queue_revocation(session_id=session_id)
        new_session_id = await service.issue_session(
            tx,
            response,
            now_dt,
            owner.id,
            old_session.initial_credential_id,
            device_id=device_id,
            binding_level=1,
            auth_method="device_renewal",
            verified_at=None,
        )
        request.state.device_proof_complete_device_id = device_id
        request.state.device_proof_complete_key_id = result.device_key.key_id
        request.state.device_proof_complete_assurance_level = 1
        return {
            "ok": True,
            "session_id": str(new_session_id),
            "device_id": str(device_id),
            "assurance_level": 1,
            "device_trusted": True,
        }
    if action == "device-key-rotate-options":
        if owner is None:
            raise HTTPException(401)
        rotate_session = await service.resolve_session(tx, request, now_dt)
        service.require_current_token(rotate_session)
        if rotate_session.recovery:
            raise HTTPException(401)
        service.csrf(rotate_session, request)
        if rotate_session.binding_level < 1 or rotate_session.device_id is None:
            raise AuthFailure(401, "device_proof_invalid")
        device_id = rotate_session.device_id
        if (
            await tx.credentials.count_active_challenges(now=now_dt)
            >= MAX_ACTIVE_CHALLENGES
        ):
            raise AuthFailure(429, "rate_limited")
        challenge_value = secrets.token_urlsafe(32)
        inserted = await tx.credentials.insert_challenge(
            NewChallenge(
                purpose="device_key_rotate",
                challenge_hash=hash_challenge(challenge_value),
                binding_type="device",
                binding_id=str(device_id),
                created_at=now_dt,
                expires_at=now_dt + timedelta(seconds=settings.challenge_seconds),
                session_id=rotate_session.session_id,
                device_id=device_id,
                action_hash=digest("device-key-rotate"),
                state={},
            )
        )
        if not inserted:
            raise AuthFailure(429, "rate_limited")
        request.state.device_action_device_id = device_id
        request.state.device_action_assurance_level = rotate_session.binding_level
        return {
            "challenge": challenge_value,
            "device_id": str(device_id),
            "session_id": str(rotate_session.session_id),
            "expires_in": settings.challenge_seconds,
        }
    if action == "device-retrust":
        if owner is None:
            raise HTTPException(401)
        retrust_session = await service.resolve_session(
            tx, request, now_dt, enforce_device_proof=False
        )
        service.require_current_token(retrust_session)
        if retrust_session.recovery:
            raise HTTPException(401)
        service.csrf(retrust_session, request)
        service.require_step_up("device-retrust", retrust_session, now_dt)
        body_device_id = body.get("device_id")
        issue_level1_session = False
        if retrust_session.binding_level >= 1:
            if retrust_session.device_id is None:
                raise AuthFailure(401, "device_proof_invalid")
            device_id = retrust_session.device_id
            if body_device_id is not None:
                try:
                    if UUID(str(body_device_id)) != device_id:
                        raise AuthFailure(401, "device_proof_invalid")
                except ValueError:
                    raise AuthFailure(422, "invalid_request") from None
        elif retrust_session.binding_level == 0 and retrust_session.device_id is None:
            try:
                device_id = UUID(str(body_device_id))
            except ValueError:
                raise AuthFailure(422, "invalid_request") from None
            issue_level1_session = True
        else:
            raise AuthFailure(401, "device_proof_invalid")
        device = await tx.devices.lock_device(device_id)
        if device is None or device.owner_id != owner.id:
            raise AuthFailure(401, "device_proof_invalid")
        if device.revoked_at is not None or device.trust_state == "revoked":
            raise AuthFailure(401, "device_revoked")
        if device.trust_state not in ("trusted", "expired"):
            raise AuthFailure(401, "device_proof_invalid")
        proof = request.headers.get(DEVICE_PROOF_HEADER)
        if not isinstance(proof, str) or not proof.strip():
            raise AuthFailure(401, "device_proof_required")
        locked_device_id = device.id

        async def retrust_audit(record: DeviceProofAuditRecord) -> None:
            if record.outcome != "denied":
                return
            await tx.append_audit(
                AuthAuditRecord(
                    event="device_proof",
                    outcome="denied",
                    trace_id=request_trace_id(request),
                    occurred_at=record.occurred_at,
                    actor_id=owner.id,
                    session_id=retrust_session.session_id,
                    target_id=f"device:{locked_device_id}",
                    status_code=401,
                    error_code=record.error_code or "device_proof_invalid",
                    device_id=record.device_id or locked_device_id,
                    key_id=record.key_id,
                    reason=record.reason,
                )
            )

        result = await verify_device_proof(
            proof=proof,
            expected_aud=settings.origin,
            expected_htm="POST",
            expected_htu=canonical_uri(request),
            now=now_dt,
            lookup=_RetrustDeviceProofLookup(tx, device),
            replay_store=tx.jti,
            expected_session_id=retrust_session.session_id,
            allow_grace_key=False,
            iat_window_seconds=settings.proof_iat_window_seconds,
            audit=retrust_audit,
        )
        if not result.ok:
            if result.error_code == "auth_unavailable":
                raise AuthUnavailable
            raise AuthFailure(401, result.error_code or "device_proof_invalid")
        if (
            result.device is None
            or result.device.id != device.id
            or result.device_key is None
            or result.device_key.device_id != device.id
        ):
            raise AuthFailure(401, "device_proof_invalid")
        expected_version = device.version
        if device.trust_state == "trusted":
            if not await tx.devices.update_device_trust(
                device.id,
                trust_state="expired",
                assurance_level=device.assurance_level,
                trust_established_at=device.trust_established_at,
                trust_expires_at=device.trust_expires_at,
                now=now_dt,
                expected_version=expected_version,
            ):
                raise AuthFailure(409, "conflict")
            expected_version += 1
        trust_expires_at = now_dt + timedelta(seconds=settings.device_trust_seconds)
        updated = await tx.devices.update_device_trust(
            device.id,
            trust_state="trusted",
            assurance_level=1,
            trust_established_at=now_dt,
            trust_expires_at=trust_expires_at,
            now=now_dt,
            expected_version=expected_version,
        )
        if not updated:
            raise AuthFailure(409, "conflict")
        request.state.device_action_device_id = device.id
        request.state.device_action_key_id = result.device_key.key_id
        request.state.device_action_assurance_level = 1
        session_id = retrust_session.session_id
        if issue_level1_session:
            revoked = await tx.sessions.revoke_session(
                retrust_session.session_id,
                reason="device_retrusted",
                now=now_dt,
            )
            if not revoked:
                raise AuthFailure(401, "session_revoked")
            await tx.devices.append_revocation(
                entity_type="auth_session",
                entity_id=retrust_session.session_id,
                reason="device_retrusted",
                actor="owner",
                trace_id=request_trace_id(request),
                now=now_dt,
            )
            service._queue_revocation(session_id=retrust_session.session_id)
            session_id = await service.issue_session(
                tx,
                response,
                now_dt,
                owner.id,
                retrust_session.initial_credential_id,
                verified_at=retrust_session.last_verified_at,
                device_id=device.id,
                binding_level=1,
            )
        return {
            "ok": True,
            "session_id": str(session_id),
            "device_id": str(device.id),
            "trust_state": "trusted",
            "assurance_level": 1,
            "trust_established_at": _iso_timestamp(now_dt),
            "trust_expires_at": _iso_timestamp(trust_expires_at),
        }
    owner_id = owner.id if owner is not None else None
    active_credentials = (
        await tx.credentials.list_credentials(owner_id, active_only=True)
        if owner_id is not None
        else []
    )
    if action.endswith("-options"):
        purpose = action.removesuffix("-options")
        session_view: TokenSessionView | None = None
        recovery_registration = False
        candidate_owner_id: UUID | None = None
        extra_state: dict[str, str] = {}
        reauth_action: str | None = None
        if purpose == "setup":
            if owner is not None:
                raise HTTPException(404)
            token = str(body.get("token", ""))
            setup = await tx.credentials.get_setup_token(digest(token))
            if (
                setup is None
                or setup.consumed_at is not None
                or setup.expires_at <= now_dt
            ):
                raise HTTPException(401)
            binding_type = "setup_token"
            binding_id = setup.token_hash
            candidate_owner_id = service.candidate_owner_id()
            user_id = candidate_owner_id.bytes
            extra_state = {"candidate_owner_id": str(candidate_owner_id)}
        elif purpose in ("register", "reauth"):
            session_view = await service.resolve_session(tx, request, now_dt)
            service.require_current_token(session_view)
            service.csrf(session_view, request)
            if purpose == "reauth" and session_view.recovery:
                raise HTTPException(401)
            recovery_registration = purpose == "register" and session_view.recovery
            if purpose == "register" and not session_view.recovery:
                service.require_step_up("register-options", session_view, now_dt)
            if owner is None:
                raise HTTPException(401)
            if purpose == "reauth":
                raw_action = body.get("action")
                if raw_action is not None:
                    if (
                        not isinstance(raw_action, str)
                        or not 1 <= len(raw_action) <= 128
                        or _contains_control_characters(raw_action)
                    ):
                        raise AuthFailure(422, "invalid_request")
                    reauth_action = raw_action
                binding_id = digest(request.cookies.get(COOKIE, ""))
            else:
                binding_id = str(session_view.session_id)
            binding_type = "session"
            user_id = owner.id.bytes
        elif purpose == "login":
            if owner is None:
                raise AuthFailure(401, "owner_not_registered")
            binding_type = "origin"
            binding_id = settings.origin
            user_id = owner.id.bytes
        else:
            raise HTTPException(404)
        if await tx.credentials.count_active_challenges(now=now_dt) >= 32:
            raise HTTPException(429)
        credentials = [attested_credential_data(item) for item in active_credentials]
        if purpose in ("setup", "register"):
            if len(active_credentials) >= 16 and not recovery_registration:
                raise HTTPException(409)
            options, internal = service.server.register_begin(
                PublicKeyCredentialUserEntity(
                    id=user_id,
                    name="owner",
                    display_name="Owner",
                ),
                credentials=credentials,
                resident_key_requirement=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            )
        else:
            options, internal = service.server.authenticate_begin(
                credentials=credentials,
                user_verification=AUTHENTICATION_VERIFICATION[purpose],
            )
        flow = secrets.token_urlsafe(32)
        inserted = await tx.credentials.insert_challenge(
            NewChallenge(
                purpose=purpose,
                challenge_hash=digest(flow),
                binding_type=binding_type,
                binding_id=binding_id,
                created_at=now_dt,
                expires_at=now_dt + timedelta(seconds=settings.challenge_seconds),
                session_id=(
                    session_view.session_id if session_view is not None else None
                ),
                device_id=(
                    session_view.device_id
                    if purpose == "reauth" and session_view is not None
                    else None
                ),
                action_hash=(
                    digest(f"{settings.origin}:{reauth_action}")
                    if purpose == "reauth" and reauth_action is not None
                    else None
                ),
                state={
                    **internal,
                    **extra_state,
                    **({"origin": settings.origin} if purpose == "reauth" else {}),
                },
            )
        )
        if not inserted:
            raise HTTPException(429)
        response.set_cookie(
            FLOW,
            flow,
            max_age=settings.challenge_seconds,
            secure=True,
            httponly=True,
            samesite="strict",
        )
        return dict(options)
    if action == "complete":
        flow = request.cookies.get(FLOW, "")
        challenge_hash = digest(flow)
        challenge = await tx.get_challenge_by_hash(challenge_hash)
        if challenge is None or challenge.expires_at <= now_dt:
            raise AuthFailure(401, "challenge_invalid")
        purpose = challenge.purpose
        session_view = None
        if purpose in ("register", "reauth"):
            session_view = await service.resolve_session(tx, request, now_dt)
            service.require_current_token(session_view)
            service.csrf(session_view, request)
            if challenge.binding_type != "session":
                raise AuthFailure(401, "challenge_invalid")
            if purpose == "reauth":
                if (
                    session_view.session_id != challenge.session_id
                    or session_view.device_id != challenge.device_id
                    or challenge.binding_id != digest(request.cookies.get(COOKIE, ""))
                    or challenge.state.get("origin") != settings.origin
                ):
                    raise AuthFailure(401, "challenge_invalid")
                raw_action = body.get("action")
                expected_action_hash: str | None = None
                if raw_action is not None:
                    if (
                        not isinstance(raw_action, str)
                        or not 1 <= len(raw_action) <= 128
                        or _contains_control_characters(raw_action)
                    ):
                        raise AuthFailure(422, "invalid_request")
                    expected_action_hash = digest(f"{settings.origin}:{raw_action}")
                if challenge.action_hash != expected_action_hash:
                    raise AuthFailure(401, "challenge_invalid")
                if session_view.recovery:
                    raise HTTPException(401)
            else:
                if (
                    session_view.session_id != challenge.session_id
                    or challenge.binding_id != str(session_view.session_id)
                ):
                    raise HTTPException(401)
                if not session_view.recovery:
                    service.require_step_up("register-options", session_view, now_dt)
        elif purpose == "setup":
            if (
                owner is not None
                or challenge.session_id is not None
                or challenge.binding_type != "setup_token"
            ):
                raise HTTPException(401)
            setup = await tx.credentials.get_setup_token(challenge.binding_id)
            if (
                setup is None
                or setup.consumed_at is not None
                or setup.expires_at <= now_dt
            ):
                raise HTTPException(401)
        elif purpose == "login":
            if (
                owner is None
                or challenge.session_id is not None
                or challenge.binding_type != "origin"
                or challenge.binding_id != settings.origin
            ):
                raise HTTPException(401)
        else:
            raise HTTPException(401)
        consumed = await tx.credentials.consume_challenge(
            challenge_hash=challenge_hash,
            purpose=purpose,
            binding_type=challenge.binding_type,
            binding_id=challenge.binding_id,
            session_id=challenge.session_id,
            device_id=challenge.device_id,
            action_hash=challenge.action_hash,
            now=now_dt,
        )
        if consumed is None:
            raise AuthFailure(401, "challenge_invalid")
        challenge = consumed
        credential_response = body["credential"]
        if purpose in ("setup", "register"):
            if purpose == "setup":
                if await tx.devices.get_owner() is not None:
                    raise HTTPException(401)
                raw_candidate = challenge.state.get("candidate_owner_id")
                if not isinstance(raw_candidate, str):
                    raise ValueError("Missing candidate owner")
                candidate_owner_id = UUID(raw_candidate)
            auth_data = service.server.register_complete(
                challenge.state, credential_response
            )
            uv = auth_data.is_user_verified()
            if not uv:
                raise AuthFailure(401, "step_up_required")
            data = auth_data.credential_data
            if data is None:
                raise ValueError("Missing credential")
            identifier = websafe_encode(data.credential_id)
            if (
                await tx.credentials.get_credential_by_credential_id(identifier)
                is not None
            ):
                raise HTTPException(409)
            if purpose == "setup":
                assert candidate_owner_id is not None
                if not await tx.credentials.consume_setup_token(
                    challenge.binding_id, now=now_dt
                ):
                    raise HTTPException(401)
                if not await tx.devices.create_owner(candidate_owner_id, now=now_dt):
                    raise HTTPException(401)
                await tx.credentials.invalidate_challenges(
                    now=now_dt, all_challenges=True
                )
                new_owner_id = candidate_owner_id
            else:
                assert session_view is not None
                assert owner is not None
                new_owner_id = owner.id
            credential_record_id = uuid4()
            aaguid_bytes = bytes(data.aaguid)
            created = await tx.credentials.insert_credential(
                NewPasskeyCredential(
                    id=credential_record_id,
                    owner_id=new_owner_id,
                    credential_id=identifier,
                    public_key=bytes(data)[18 + len(data.credential_id) :],
                    aaguid=(UUID(bytes=aaguid_bytes) if any(aaguid_bytes) else None),
                    sign_count=auth_data.counter,
                    flags=int(auth_data.flags),
                    backup_eligible=bool(auth_data.flags & AuthenticatorData.FLAG.BE),
                    backup_state=bool(auth_data.flags & AuthenticatorData.FLAG.BS),
                    label=(str(body.get("label") or "").strip() or "Passkey")[:80],
                    created_at=now_dt,
                )
            )
            if not created:
                raise HTTPException(409)
            if purpose == "register":
                assert session_view is not None
                revoked = await tx.sessions.revoke_session(
                    session_view.session_id,
                    reason="registered",
                    now=now_dt,
                )
                if revoked:
                    await tx.devices.append_revocation(
                        entity_type="auth_session",
                        entity_id=session_view.session_id,
                        reason="registered",
                        actor="owner",
                        trace_id=request_trace_id(request),
                        now=now_dt,
                    )
                    service._queue_revocation(session_id=session_view.session_id)
                expires_at = (
                    None if session_view.recovery else session_view.absolute_expires_at
                )
                await service.issue_session(
                    tx,
                    response,
                    now_dt,
                    new_owner_id,
                    credential_record_id,
                    expires_at=expires_at,
                    verified_at=now_dt if uv else None,
                )
            else:
                await service.issue_session(
                    tx,
                    response,
                    now_dt,
                    new_owner_id,
                    credential_record_id,
                    verified_at=now_dt if uv else None,
                )
        else:
            assert owner is not None
            credentials = [
                attested_credential_data(item)
                for item in await tx.credentials.list_credentials(
                    owner.id, active_only=True
                )
            ]
            credential = service.server.authenticate_complete(
                challenge.state, credentials, credential_response
            )
            identifier = websafe_encode(credential.credential_id)
            item = await tx.credentials.get_credential_by_credential_id(identifier)
            if item is None or item.revoked_at is not None:
                raise HTTPException(401)
            assertion = AuthenticationResponse.from_dict(credential_response)
            auth_data = assertion.response.authenticator_data
            uv = auth_data.is_user_verified()
            if purpose == "reauth" and not uv:
                raise AuthFailure(401, "step_up_required")
            if assertion.response.user_handle not in (None, owner.id.bytes):
                raise HTTPException(401)
            updated = await tx.credentials.update_credential_assertion(
                item.id,
                sign_count=auth_data.counter,
                flags=int(auth_data.flags),
                backup_eligible=bool(auth_data.flags & AuthenticatorData.FLAG.BE),
                backup_state=bool(auth_data.flags & AuthenticatorData.FLAG.BS),
                last_used_at=now_dt,
                now=now_dt,
            )
            if not updated:
                raise HTTPException(401)
            if purpose == "reauth":
                assert session_view is not None
                await service.rotate_session(
                    tx,
                    request,
                    response,
                    session_view,
                    now_dt,
                    mark_verified=True,
                )
            else:
                await service.issue_session(
                    tx,
                    response,
                    now_dt,
                    owner.id,
                    item.id,
                    verified_at=now_dt if uv else None,
                )
        response.delete_cookie(FLOW, secure=True, httponly=True, samesite="strict")
        return {"ok": True}
    if action == "recover":
        if owner is None:
            raise HTTPException(401)
        code = str(body.get("code", ""))
        selected = None
        for entry in await tx.credentials.list_active_recovery_codes(
            owner.id, now=now_dt
        ):
            if verify_recovery_code(entry, code):
                selected = entry
                break
        if selected is None:
            raise HTTPException(401)
        if not await tx.credentials.consume_recovery_code(selected.id, now=now_dt):
            raise HTTPException(401)
        trace_id = request_trace_id(request)
        revoked_sessions = await tx.sessions.revoke_all_sessions(
            owner.id, reason="recovery", now=now_dt
        )
        for session_id in revoked_sessions:
            await tx.devices.append_revocation(
                entity_type="auth_session",
                entity_id=session_id,
                reason="recovery",
                actor="owner",
                trace_id=trace_id,
                now=now_dt,
            )
            service._queue_revocation(session_id=session_id)
        for device in await tx.devices.list_devices(owner.id):
            device_revoked = await tx.devices.mark_device_revoked(
                device.id, reason="recovery", now=now_dt
            )
            if device_revoked:
                await tx.devices.append_revocation(
                    entity_type="device",
                    entity_id=device.id,
                    reason="recovery",
                    actor="owner",
                    trace_id=trace_id,
                    now=now_dt,
                )
            revoked_keys = await tx.devices.revoke_device_keys(
                device.id, reason="recovery", now=now_dt
            )
            for key_pk in revoked_keys:
                await tx.devices.append_revocation(
                    entity_type="device_key",
                    entity_id=key_pk,
                    reason="recovery",
                    actor="owner",
                    trace_id=trace_id,
                    now=now_dt,
                )
            if device_revoked or revoked_keys:
                service._queue_revocation(device_id=device.id)
        revoked_credentials = await tx.credentials.revoke_all_credentials(
            owner.id, reason="recovery", now=now_dt
        )
        for credential_id in revoked_credentials:
            await tx.devices.append_revocation(
                entity_type="passkey_credential",
                entity_id=credential_id,
                reason="recovery",
                actor="owner",
                trace_id=trace_id,
                now=now_dt,
            )
        await tx.credentials.invalidate_challenges(now=now_dt, all_challenges=True)
        await tx.credentials.revoke_recovery_codes(owner.id, now=now_dt)
        service._queue_revocation(owner_id=owner.id)
        await service.issue_session(
            tx,
            response,
            now_dt,
            owner.id,
            None,
            recovery=True,
            binding_level=0,
            auth_method="recovery",
        )
        return {
            "ok": True,
            "registration_required": True,
            "existing_passkeys_revoked": True,
        }
    if owner is None:
        raise HTTPException(401)
    session = await service.resolve_session(
        tx,
        request,
        now_dt,
        enforce_device_proof=action != "device-key-rotate",
    )
    service.csrf(session, request)
    if session.recovery and action != "logout":
        raise HTTPException(401)
    if action == "connection-ticket":
        service.require_current_token(session)
        return await service.issue_connection_ticket(
            tx, session, body.get("purpose"), now_dt
        )
    if action == "rotate":
        service.require_current_token(session)
    elif action not in ("sessions", "credentials", "logout"):
        service.require_current_token(session)
        service.require_step_up(action, session, now_dt)
    if action == "sessions":
        credential_names: dict[UUID, str | None] = {}
        items = []
        for record in await tx.sessions.list_sessions(owner.id):
            credential_id = None
            if record.initial_credential_id is not None:
                if record.initial_credential_id not in credential_names:
                    credential = await tx.credentials.get_credential(
                        record.initial_credential_id
                    )
                    credential_names[record.initial_credential_id] = (
                        credential.credential_id if credential is not None else None
                    )
                credential_id = credential_names[record.initial_credential_id]
            items.append(
                {
                    "id": str(record.id),
                    "current": record.id == session.session_id,
                    "issued": record.issued_at.timestamp(),
                    "seen": record.last_activity_at.timestamp(),
                    "expires": record.absolute_expires_at.timestamp(),
                    "credential_id": credential_id,
                }
            )
        return {"items": items}
    if action == "credentials":
        active = await tx.credentials.list_credentials(owner.id, active_only=True)
        return {
            "items": [
                {
                    "id": item.credential_id,
                    "label": item.label,
                    "sync_kind": (
                        "synced"
                        if item.backup_eligible is True
                        else "device_bound"
                        if item.backup_eligible is False
                        else "unknown"
                    ),
                    "created_at": _iso_timestamp(item.created_at),
                    "last_used_at": _iso_timestamp(item.last_used_at),
                }
                for item in active
            ]
        }
    if action == "recovery-codes":
        codes = [secrets.token_urlsafe(24) for _ in range(8)]
        records = []
        for code in codes:
            salt = secrets.token_hex(16)
            records.append(
                NewRecoveryCode(
                    salt=salt,
                    digest=recovery_digest(salt, code),
                    expires_at=now_dt + timedelta(seconds=settings.recovery_seconds),
                )
            )
        await tx.credentials.replace_recovery_codes(
            owner.id, records=records, now=now_dt
        )
        return {"codes": codes}
    if action == "rotate":
        await service.rotate_session(tx, request, response, session, now_dt)
        return {"ok": True}
    if action == "device-rename":
        try:
            target_device_id = UUID(str(body.get("id", "")))
        except ValueError:
            raise AuthFailure(422, "invalid_request") from None
        name = body.get("name")
        if not isinstance(name, str) or _contains_control_characters(name):
            raise AuthFailure(422, "invalid_request")
        name = name.strip()
        if not 1 <= len(name) <= 120:
            raise AuthFailure(422, "invalid_request")
        device = await tx.devices.lock_device(target_device_id)
        if device is None or device.owner_id != owner.id:
            raise HTTPException(404)
        if device.revoked_at is not None or device.trust_state == "revoked":
            raise AuthFailure(409, "conflict")
        if not await tx.devices.rename_device(target_device_id, name=name, now=now_dt):
            raise AuthFailure(409, "conflict")
        request.state.device_action_device_id = target_device_id
        request.state.device_action_assurance_level = session.binding_level
        return {"ok": True, "id": str(target_device_id), "name": name}
    if action == "revoke-device":
        try:
            target_device_id = UUID(str(body.get("id", "")))
        except ValueError:
            raise AuthFailure(422, "invalid_request") from None
        device = await tx.devices.lock_device(target_device_id)
        if device is None or device.owner_id != owner.id:
            raise HTTPException(404)
        if device.revoked_at is not None or device.trust_state == "revoked":
            raise HTTPException(404)
        if not await tx.devices.mark_device_revoked(
            target_device_id, reason="owner_revoked", now=now_dt
        ):
            raise HTTPException(404)
        revoked_keys = await tx.devices.revoke_device_keys(
            target_device_id, reason="owner_revoked", now=now_dt
        )
        revoked_sessions = await tx.sessions.revoke_sessions_for_device(
            target_device_id, reason="device_revoked", now=now_dt
        )
        await tx.devices.append_revocation(
            entity_type="device",
            entity_id=target_device_id,
            reason="owner_revoked",
            actor="owner",
            trace_id=request_trace_id(request),
            now=now_dt,
        )
        for key_pk in revoked_keys:
            await tx.devices.append_revocation(
                entity_type="device_key",
                entity_id=key_pk,
                reason="owner_revoked",
                actor="owner",
                trace_id=request_trace_id(request),
                now=now_dt,
            )
        for revoked_session_id in revoked_sessions:
            await tx.devices.append_revocation(
                entity_type="auth_session",
                entity_id=revoked_session_id,
                reason="device_revoked",
                actor="owner",
                trace_id=request_trace_id(request),
                now=now_dt,
            )
        await tx.credentials.invalidate_challenges(
            now=now_dt, device_id=target_device_id
        )
        for revoked_session_id in revoked_sessions:
            await tx.credentials.invalidate_challenges(
                now=now_dt, session_id=revoked_session_id
            )
        service._queue_revocation(device_id=target_device_id)
        if session.device_id == target_device_id:
            delete_session_cookies(response)
        request.state.device_action_device_id = target_device_id
        request.state.device_action_assurance_level = session.binding_level
        return {
            "ok": True,
            "id": str(target_device_id),
            "revoked_sessions": len(revoked_sessions),
            "revoked_keys": len(revoked_keys),
        }
    if action == "device-key-rotate":
        if session.binding_level < 1 or session.device_id is None:
            raise AuthFailure(401, "device_proof_invalid")
        challenge_value = body.get("challenge")
        if not isinstance(challenge_value, str) or not challenge_value:
            raise AuthFailure(401, "challenge_invalid")
        old_proof = body.get("old_proof")
        if not isinstance(old_proof, str) or not old_proof.strip():
            raise AuthFailure(401, "device_proof_required")
        new_proof = body.get("new_proof")
        if not isinstance(new_proof, str) or not new_proof.strip():
            raise AuthFailure(401, "device_proof_required")
        new_key_id = body.get("new_key_id")
        if not isinstance(new_key_id, str) or not 1 <= len(new_key_id.strip()) <= 128:
            raise AuthFailure(422, "invalid_request")
        new_key_id = new_key_id.strip()
        jwk = body.get("new_public_key_jwk")
        if not isinstance(jwk, dict) or _load_public_key(jwk) is None:
            raise AuthFailure(422, "invalid_request")
        protection = body.get("protection", "software_non_extractable")
        if not isinstance(protection, str) or protection not in DEVICE_PROTECTIONS:
            raise AuthFailure(422, "invalid_request")
        device_id = session.device_id
        if await tx.devices.get_device_key_by_key_id(new_key_id) is not None:
            raise AuthFailure(409, "conflict")
        device = await tx.devices.lock_device(device_id)
        if device is None or device.owner_id != owner.id:
            raise AuthFailure(401, "device_proof_invalid")
        if device.revoked_at is not None or device.trust_state == "revoked":
            raise AuthFailure(401, "device_revoked")
        if not is_device_trust_active(device, now=now_dt):
            raise AuthFailure(401, "device_trust_expired")
        challenge_hash = hash_challenge(challenge_value)

        async def rotate_audit(record: DeviceProofAuditRecord) -> None:
            if record.outcome != "denied":
                return
            await tx.append_audit(
                AuthAuditRecord(
                    event="device_proof",
                    outcome="denied",
                    trace_id=request_trace_id(request),
                    occurred_at=record.occurred_at,
                    actor_id=owner.id,
                    session_id=session.session_id,
                    target_id=f"device:{device_id}",
                    status_code=401,
                    error_code=record.error_code or "device_proof_invalid",
                    device_id=record.device_id or device_id,
                    key_id=record.key_id,
                    reason=record.reason,
                )
            )

        consumed_rotate_challenge = False

        async def consume_rotate_challenge(
            context: DeviceProofChallengeContext,
        ) -> bool:
            nonlocal consumed_rotate_challenge
            if context.device_id != device_id:
                return False
            record = await tx.credentials.consume_challenge(
                challenge_hash=challenge_hash,
                purpose="device_key_rotate",
                binding_type="device",
                binding_id=str(device_id),
                session_id=session.session_id,
                device_id=device_id,
                action_hash=digest("device-key-rotate"),
                now=now_dt,
            )
            if record is None:
                return False
            consumed_rotate_challenge = True
            return True

        old_result = await verify_device_proof(
            proof=old_proof,
            expected_aud=settings.origin,
            expected_htm="POST",
            expected_htu=canonical_uri(request),
            now=now_dt,
            lookup=_TxDeviceProofLookup(tx),
            replay_store=tx.jti,
            expected_session_id=session.session_id,
            allow_grace_key=False,
            iat_window_seconds=settings.proof_iat_window_seconds,
            expected_challenge_hash=challenge_hash,
            consume_challenge=consume_rotate_challenge,
            challenge_purpose="device_key_rotate",
            audit=rotate_audit,
        )
        if not old_result.ok:
            if old_result.error_code == "auth_unavailable":
                raise AuthUnavailable
            if old_result.audit_reason in (
                "challenge_rejected",
                "challenge_mismatch",
                "challenge_missing",
            ):
                raise AuthFailure(401, "challenge_invalid")
            raise AuthFailure(401, old_result.error_code or "device_proof_invalid")
        if (
            old_result.device is None
            or old_result.device.id != device_id
            or old_result.device_key is None
            or old_result.device_key.device_id != device_id
        ):
            raise AuthFailure(401, "device_proof_invalid")
        if not consumed_rotate_challenge:
            raise AuthFailure(401, "challenge_invalid")
        new_key_record = DeviceKeyRecord(
            id=uuid4(),
            device_id=device_id,
            key_id=new_key_id,
            public_key_jwk=dict(jwk),
            algorithm="ES256",
            protection=protection,
            created_at=now_dt,
            last_used_at=None,
            expires_at=None,
            rotated_from_key_id=None,
            retired_at=None,
            revoked_at=None,
            revoked_reason=None,
        )
        new_result = await verify_device_proof(
            proof=new_proof,
            expected_aud=settings.origin,
            expected_htm="POST",
            expected_htu=canonical_uri(request),
            now=now_dt,
            lookup=_PendingDeviceKeyLookup(tx, device, new_key_record),
            replay_store=tx.jti,
            expected_session_id=session.session_id,
            allow_grace_key=False,
            iat_window_seconds=settings.proof_iat_window_seconds,
            expected_challenge_hash=challenge_hash,
            audit=rotate_audit,
        )
        if not new_result.ok:
            if new_result.error_code == "auth_unavailable":
                raise AuthUnavailable
            if new_result.audit_reason in (
                "challenge_rejected",
                "challenge_mismatch",
                "challenge_missing",
            ):
                raise AuthFailure(401, "challenge_invalid")
            raise AuthFailure(401, new_result.error_code or "device_proof_invalid")
        if (
            new_result.device is None
            or new_result.device.id != device_id
            or new_result.device_key is None
            or new_result.device_key.key_id != new_key_id
            or new_result.device_key.device_id != device_id
        ):
            raise AuthFailure(401, "device_proof_invalid")
        rotated = await tx.devices.rotate_device_key(
            old_key_pk=old_result.device_key.id,
            new_key=NewDeviceKey(
                id=new_key_record.id,
                device_id=device_id,
                key_id=new_key_id,
                public_key_jwk=dict(jwk),
                created_at=now_dt,
                algorithm="ES256",
                protection=protection,
            ),
            now=now_dt,
            grace_expires_at=now_dt + timedelta(seconds=settings.token_grace_seconds),
        )
        if not rotated:
            raise AuthFailure(409, "conflict")
        request.state.device_action_device_id = device_id
        request.state.device_action_key_id = new_key_id
        request.state.device_action_assurance_level = session.binding_level
        return {
            "ok": True,
            "device_id": str(device_id),
            "key_id": new_key_id,
            "assurance_level": session.binding_level,
            "grace_expires_in": settings.token_grace_seconds,
        }
    if action == "revoke-credential":
        identifier = str(body.get("id", ""))
        selected = await tx.credentials.get_credential_by_credential_id(identifier)
        if selected is None:
            raise HTTPException(404)
        status = await tx.credentials.revoke_credential(
            selected.id, reason="owner_revoked", now=now_dt
        )
        if status in ("not_found", "already_revoked"):
            raise HTTPException(404)
        if status == "last_active":
            raise HTTPException(409)
        await tx.devices.append_revocation(
            entity_type="passkey_credential",
            entity_id=selected.id,
            reason="owner_revoked",
            actor="owner",
            trace_id=request_trace_id(request),
            now=now_dt,
        )
        revoked_sessions = await tx.sessions.revoke_sessions_for_credential(
            selected.id, reason="credential_revoked", now=now_dt
        )
        for session_id in revoked_sessions:
            await tx.devices.append_revocation(
                entity_type="auth_session",
                entity_id=session_id,
                reason="credential_revoked",
                actor="owner",
                trace_id=request_trace_id(request),
                now=now_dt,
            )
            service._queue_revocation(session_id=session_id)
        await tx.credentials.invalidate_challenges(
            now=now_dt, credential_id=selected.id
        )
        for session_id in revoked_sessions:
            await tx.credentials.invalidate_challenges(
                now=now_dt, session_id=session_id
            )
        if session.session_id in revoked_sessions:
            delete_session_cookies(response)
        return {"ok": True}
    if action in ("revoke-all", "revoke-session", "logout"):
        revoked_sessions: list[UUID] = []
        reason = "owner_revoked"
        if action == "revoke-all":
            revoked_sessions = await tx.sessions.revoke_all_sessions(
                owner.id, reason="owner_revoked", now=now_dt
            )
        elif action == "logout":
            reason = "logout"
            if await tx.sessions.revoke_session(
                session.session_id, reason="logout", now=now_dt
            ):
                revoked_sessions = [session.session_id]
        else:
            try:
                target = UUID(str(body.get("id", "")))
            except ValueError:
                target = None
            if target is not None:
                record = await tx.sessions.lock_session(target)
                if (
                    record is not None
                    and record.owner_id == owner.id
                    and await tx.sessions.revoke_session(
                        target, reason="owner_revoked", now=now_dt
                    )
                ):
                    revoked_sessions = [target]
        for session_id in revoked_sessions:
            await tx.devices.append_revocation(
                entity_type="auth_session",
                entity_id=session_id,
                reason=reason,
                actor="owner",
                trace_id=request_trace_id(request),
                now=now_dt,
            )
            service._queue_revocation(session_id=session_id)
        if action == "revoke-all":
            service._queue_revocation(owner_id=owner.id)
        if session.session_id in revoked_sessions:
            delete_session_cookies(response)
        return {"ok": True}
    return {"ok": True}
