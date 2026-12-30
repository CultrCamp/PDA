"""Passkey authentication for a single owner (FR-12/26/27)."""

import hashlib
import json
import logging
import secrets
import time
from contextlib import AbstractAsyncContextManager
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

from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_credentials import (
    NewChallenge,
    NewPasskeyCredential,
    NewRecoveryCode,
    PasskeyCredentialRecord,
    RecoveryCodeRecord,
)
from pda_persistence.auth_devices import AuthAuditRecord
from pda_persistence.auth_sessions import (
    AuthMethod,
    NewSession,
    NewSessionToken,
    TokenSessionView,
    is_token_valid_for_auth,
)
from pda_persistence.auth_store import (
    MemoryNormalizedAuthStore,
    NormalizedAuthStoreProtocol,
    NormalizedAuthTx,
)

COOKIE = "__Host-pda-session"
FLOW = "__Host-pda-ceremony"
CSRF = "__Host-pda-csrf"
RECOVERY_KDF_ITERATIONS = 100_000
MAX_RECOVERY_KDF_ITERATIONS = 1_000_000
logger = logging.getLogger(__name__)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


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
    challenge_seconds: PositiveInt = 120
    reauth_seconds: PositiveInt = 300
    recovery_seconds: PositiveInt = 2592000
    token_grace_seconds: int = Field(default=60, gt=0)
    activity_write_interval_seconds: int = Field(default=60, ge=0)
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
        return self


class AuthService:
    def __init__(
        self, settings: AuthSettings, store: NormalizedAuthStoreProtocol | None
    ) -> None:
        self.settings = settings
        self.store = store
        self.server = Fido2Server(
            PublicKeyCredentialRpEntity(
                id=urlsplit(settings.origin).hostname, name="PDA"
            ),
            verify_origin=lambda origin: origin == settings.origin,
            verify_top_origin=reject_cross_origin,
            timeout=settings.challenge_seconds * 1000,
        )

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

    async def resolve_session(
        self,
        tx: NormalizedAuthTx,
        request: Request | WebSocket,
        now_dt: datetime,
    ) -> TokenSessionView:
        view = await tx.sessions.find_token(digest(request.cookies.get(COOKIE, "")))
        if view is None:
            raise AuthFailure(401, "session_missing")
        if view.revoked_at is not None or view.token_revoked_at is not None:
            raise AuthFailure(401, "session_revoked")
        if now_dt >= view.absolute_expires_at:
            raise AuthFailure(401, "session_expired")
        if (
            view.last_activity_at + timedelta(seconds=self.settings.idle_seconds)
            <= now_dt
        ):
            raise AuthFailure(401, "session_idle_expired")
        allowed, _is_grace = is_token_valid_for_auth(
            view, now=now_dt, idle_seconds=self.settings.idle_seconds
        )
        if not allowed:
            raise AuthFailure(401, "session_revoked")
        return view

    def require_current_token(self, view: TokenSessionView) -> None:
        if view.retired_at is not None:
            raise AuthFailure(401, "session_revoked")

    def is_uv_fresh(self, view: TokenSessionView, now_dt: datetime) -> bool:
        return view.last_verified_at is not None and (
            now_dt - view.last_verified_at
            < timedelta(seconds=self.settings.reauth_seconds)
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
            await self.resolve_session(tx, request, now_dt)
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
        if failure is None and action in ("complete", "recover"):
            actor_id = owner_id
        target = f"owner:{owner_id}" if owner_id else None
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
        )

    async def record_rejection(
        self, request: Request | WebSocket, action: str, failure: HTTPException
    ) -> None:
        try:
            async with self.transaction() as tx:
                await tx.append_audit(
                    await self.audit_record(tx, request, action, utc_now(), failure)
                )
        except AuthUnavailable:
            # The request is already denied. Preserve that denial if durable
            # auditing is down, and emit only bounded, nonsecret metadata.
            logger.warning(
                "auth_rejection_audit_unavailable status=%s", failure.status_code
            )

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
    ) -> UUID:
        mutation = isinstance(request, WebSocket) or request.method not in (
            "GET",
            "HEAD",
        )
        try:
            self.boundary(request, mutation=mutation)
        except HTTPException as exc:
            await self.record_rejection(request, "request_boundary", exc)
            raise
        failure = None
        owner_id = None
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
                    session = await self.resolve_session(tx, request, now_dt)
                    if session.recovery:
                        raise HTTPException(401)
                    if mutation and not isinstance(request, WebSocket):
                        self.csrf(session, request)
                    if not revalidate:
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
                await tx.append_audit(
                    await self.audit_record(
                        tx,
                        request,
                        "disabled_access"
                        if self.settings.mode == "disabled"
                        else "session_access",
                        now_dt,
                        failure,
                        context=context,
                    )
                )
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
    ) -> UUID:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        absolute = expires_at or now_dt + timedelta(
            seconds=self.settings.reauth_seconds
            if recovery
            else self.settings.absolute_seconds
        )
        session_id = uuid4()
        auth_method: AuthMethod = "recovery" if recovery else "passkey"
        await tx.sessions.create_session(
            session=NewSession(
                id=session_id,
                owner_id=owner_id,
                auth_method=auth_method,
                issued_at=now_dt,
                last_activity_at=now_dt,
                absolute_expires_at=absolute,
                initial_credential_id=credential_id,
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
        self.set_session_cookies(
            response, token, csrf, session.absolute_expires_at, now_dt
        )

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
    async def unavailable(_request: Request, _exc: AuthUnavailable):
        return JSONResponse(
            {
                "code": "auth_unavailable",
                "message": "인증 저장소를 사용할 수 없습니다.",
            },
            status_code=503,
        )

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
            try:
                session = await service.resolve_session(tx, request, utc_now())
                authenticated = not session.recovery
                recovery_pending = session.recovery
            except HTTPException:
                pass
            return {
                "mode": settings.mode,
                "setup_pending": owner is None,
                "authenticated": authenticated,
                "recovery_pending": recovery_pending,
                "warning": "앱 인증이 꺼져 있습니다. 외부 보호 계층이 필요합니다."
                if settings.mode == "disabled"
                else None,
            }

    @app.post("/api/v1/auth/{action}")
    async def command(action: str, request: Request, response: Response):
        # Kept within one transaction so failed attempts and consumed challenges
        # also commit. Errors are raised only after the durable audit is saved.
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
            await tx.append_audit(
                await service.audit_record(
                    tx, request, action, now_dt, failure, body=body, context=context
                )
            )
        if failure:
            raise failure
        return result

    from pda_api.tools import install_tools

    install_tools(app, service)
    return service


ACTIONS = {
    "setup-options",
    "login-options",
    "register-options",
    "reauth-options",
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
            recovery_registration = (
                purpose == "register" and session_view.recovery
            )
            if (
                purpose == "register"
                and not session_view.recovery
                and not service.is_uv_fresh(session_view, now_dt)
            ):
                raise HTTPException(401)
            if owner is None:
                raise HTTPException(401)
            binding_type = "session"
            binding_id = str(session_view.session_id)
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
        credentials = [
            attested_credential_data(item) for item in active_credentials
        ]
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
                expires_at=now_dt
                + timedelta(seconds=settings.challenge_seconds),
                session_id=(
                    session_view.session_id if session_view is not None else None
                ),
                device_id=None,
                action_hash=None,
                state={**internal, **extra_state},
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
            if (
                session_view.session_id != challenge.session_id
                or challenge.binding_id != str(session_view.session_id)
            ):
                raise HTTPException(401)
            if purpose == "reauth" and session_view.recovery:
                raise HTTPException(401)
            if (
                purpose == "register"
                and not session_view.recovery
                and not service.is_uv_fresh(session_view, now_dt)
            ):
                raise HTTPException(401)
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
                if not await tx.devices.create_owner(
                    candidate_owner_id, now=now_dt
                ):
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
                    aaguid=(
                        UUID(bytes=aaguid_bytes) if any(aaguid_bytes) else None
                    ),
                    sign_count=auth_data.counter,
                    flags=int(auth_data.flags),
                    backup_eligible=bool(
                        auth_data.flags & AuthenticatorData.FLAG.BE
                    ),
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
                expires_at = (
                    None
                    if session_view.recovery
                    else session_view.absolute_expires_at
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
                raise HTTPException(401)
            if assertion.response.user_handle not in (None, owner.id.bytes):
                raise HTTPException(401)
            updated = await tx.credentials.update_credential_assertion(
                item.id,
                sign_count=auth_data.counter,
                flags=int(auth_data.flags),
                backup_eligible=bool(
                    auth_data.flags & AuthenticatorData.FLAG.BE
                ),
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
        if not await tx.credentials.consume_recovery_code(
            selected.id, now=now_dt
        ):
            raise HTTPException(401)
        revoked_sessions = await tx.sessions.revoke_all_sessions(
            owner.id, reason="recovery", now=now_dt
        )
        for session_id in revoked_sessions:
            await tx.devices.append_revocation(
                entity_type="auth_session",
                entity_id=session_id,
                reason="recovery",
                actor="owner",
                trace_id=request_trace_id(request),
                now=now_dt,
            )
        await tx.credentials.invalidate_challenges(now=now_dt, all_challenges=True)
        await service.issue_session(
            tx, response, now_dt, owner.id, None, recovery=True
        )
        return {"ok": True, "registration_required": True}
    if owner is None:
        raise HTTPException(401)
    session = await service.resolve_session(tx, request, now_dt)
    service.csrf(session, request)
    if session.recovery:
        raise HTTPException(401)
    if action == "rotate":
        service.require_current_token(session)
    elif action not in ("sessions", "credentials", "logout"):
        service.require_current_token(session)
        if not service.is_uv_fresh(session, now_dt):
            raise HTTPException(401)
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
                {"id": item.credential_id, "label": item.label} for item in active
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
                    expires_at=now_dt
                    + timedelta(seconds=settings.recovery_seconds),
                )
            )
        await tx.credentials.replace_recovery_codes(
            owner.id, records=records, now=now_dt
        )
        return {"codes": codes}
    if action == "rotate":
        await service.rotate_session(tx, request, response, session, now_dt)
        return {"ok": True}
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
        if session.session_id in revoked_sessions:
            delete_session_cookies(response)
        return {"ok": True}
    return {"ok": True}
