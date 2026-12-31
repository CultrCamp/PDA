"""Passkey authentication for a single owner (FR-12/26/27)."""

import hashlib
import json
import logging
import secrets
import time
from typing import Literal, cast
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.responses import JSONResponse
from fido2.server import Fido2Server, reject_cross_origin
from fido2.utils import websafe_decode, websafe_encode
from fido2.webauthn import (
    AttestedCredentialData,
    AuthenticationResponse,
    PublicKeyCredentialRpEntity,
    PublicKeyCredentialUserEntity,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)
from pydantic import BaseModel, ConfigDict, PositiveInt, model_validator
from starlette.exceptions import HTTPException

from pda_logging.logging_audit import AuditRecord
from pda_persistence.auth import (
    Audit,
    AuthState,
    AuthStore,
    AuthTransaction,
    AuthUnavailable,
    Challenge,
    Credential,
    Recovery,
    Session,
)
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
RECOVERY_KDF_ITERATIONS = 100_000
MAX_RECOVERY_KDF_ITERATIONS = 1_000_000
logger = logging.getLogger(__name__)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def recovery_digest(
    salt: str, code: str, iterations: int = RECOVERY_KDF_ITERATIONS
) -> str:
    derived = hashlib.pbkdf2_hmac(
        "sha256", code.encode("utf-8"), bytes.fromhex(salt), iterations
    )
    return f"pbkdf2_sha256${iterations}${derived.hex()}"


def verify_recovery_code(entry: Recovery, code: str) -> bool:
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
        self,
        settings: AuthSettings,
        store: AuthStore | None,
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

    def transaction(self):
        if self.store is None:
            raise AuthUnavailable
        return self.store.transaction()

    def session(
        self, state: AuthState, request: Request | WebSocket, now: float
    ) -> Session:
        session = state.sessions.get(digest(request.cookies.get(COOKIE, "")))
        if session is None:
            raise AuthFailure(401, "session_missing")
        if session.revoked:
            raise AuthFailure(401, "session_revoked")
        if session.expires <= now:
            raise AuthFailure(401, "session_expired")
        if now - session.seen >= self.settings.idle_seconds:
            raise AuthFailure(401, "session_idle_expired")
        return session

    def audit_context(
        self, state: AuthState, request: Request | WebSocket, now: float
    ) -> tuple[UUID | None, UUID | None]:
        presented = state.sessions.get(digest(request.cookies.get(COOKIE, "")))
        try:
            self.session(state, request, now)
            actor_id = state.owner_id
        except HTTPException:
            actor_id = None
        return actor_id, presented.id if presented else None

    def audit_record(
        self,
        state: AuthState,
        request: Request | WebSocket,
        action: str,
        now: float,
        failure: HTTPException | None = None,
        *,
        body: dict | None = None,
        context: tuple[UUID | None, UUID | None] | None = None,
    ) -> Audit:
        actor_id, session_id = (
            context if context is not None else self.audit_context(state, request, now)
        )
        if failure is None and action in ("complete", "recover"):
            actor_id = state.owner_id
        target = f"owner:{state.owner_id}" if state.owner_id else None
        if action in ("logout", "rotate", "reauth-options") and session_id:
            target = f"session:{session_id}"
        if action == "revoke-session":
            try:
                target = f"session:{UUID(str((body or {}).get('id', '')))}"
            except ValueError:
                target = None
        if action == "revoke-credential":
            identifier = (body or {}).get("id")
            target = (
                f"credential:{digest(identifier)}"
                if isinstance(identifier, str) and identifier in state.credentials
                else None
            )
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
        return Audit(
            event=action
            if action in ACTIONS
            or action in ("session_access", "disabled_access", "request_boundary")
            else "unknown",
            outcome="denied" if failure else "ok",
            trace_id=getattr(request.state, "trace_id", uuid4()),
            at=now,
            actor_id=actor_id,
            session_id=session_id,
            target_id=target,
            status_code=failure.status_code if failure else 200,
            error_code=error_code,
        )

    def _bridge_audit_record(
        self, audit: Audit, request: Request | WebSocket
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

    def _record_auth_audit(
        self,
        tx: AuthTransaction,
        audit: Audit,
        request: Request | WebSocket,
        *,
        denied: bool,
    ) -> AuditBridgeResult:
        record = self._bridge_audit_record(audit, request)

        def write(_record: AuditRecord) -> str:
            tx.audit.append(audit)
            return record.event_id

        return self.audit_bridge.record_in_transaction(
            record, write=write, denied=denied
        )

    def _emit_committed_audits(self, records: list[AuditRecord]) -> None:
        for record in records:
            self.audit_bridge.emit_committed(record)

    async def record_rejection(
        self, request: Request | WebSocket, action: str, failure: HTTPException
    ) -> None:
        committed: list[AuditRecord] = []
        try:
            async with self.transaction() as tx:
                audit = self.audit_record(
                    tx.state, request, action, time.time(), failure
                )
                result = self._record_auth_audit(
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
            emit_audit_write_failed(domain="auth", action=action, denied=True)
            return
        self._emit_committed_audits(committed)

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
        action_name = (
            "disabled_access"
            if self.settings.mode == "disabled"
            else "session_access"
        )
        pending_audits: list[AuditRecord] = []
        try:
            async with self.transaction() as tx:
                now = time.time()
                context = self.audit_context(tx.state, request, now)
                try:
                    if tx.state.owner_id is None:
                        raise HTTPException(401)
                    if self.settings.mode == "disabled":
                        if not revalidate and purpose == "api":
                            self.rate(
                                tx.state,
                                f"api:disabled:{tx.state.owner_id}",
                                now,
                                limit=self.settings.api_limit,
                                window=self.settings.api_window,
                            )
                    else:
                        session = self.session(tx.state, request, now)
                        if session.recovery:
                            raise HTTPException(401)
                        if mutation and not isinstance(request, WebSocket):
                            self.csrf(session, request)
                        if not revalidate:
                            session.seen = now
                    owner_id = tx.state.owner_id
                except HTTPException as exc:
                    failure = exc
                if failure is not None or (
                    not revalidate and self.settings.mode == "disabled"
                ):
                    audit = self.audit_record(
                        tx.state,
                        request,
                        action_name,
                        now,
                        failure,
                        context=context,
                    )
                    audit_result = self._record_auth_audit(
                        tx, audit, request, denied=failure is not None
                    )
                    if audit_result.committed:
                        pending_audits.append(audit_result.record)
                    elif failure is None:
                        raise AuthUnavailable
        except AuthUnavailable:
            if failure is not None:
                emit_audit_write_failed(
                    domain="auth", action=action_name, denied=True
                )
                raise failure from None
            raise
        self._emit_committed_audits(pending_audits)
        if failure:
            raise failure
        if owner_id is None:
            raise HTTPException(401)
        return owner_id

    def csrf(self, session: Session, request: Request) -> None:
        if not secrets.compare_digest(
            session.csrf_hash, digest(request.headers.get("x-csrf-token", ""))
        ):
            raise AuthFailure(403, "csrf_rejected")

    def rate(
        self,
        state: AuthState,
        bucket: str,
        now: float,
        *,
        record: bool = True,
        limit: int | None = None,
        window: int | None = None,
    ) -> None:
        effective_limit = self.settings.attempt_limit if limit is None else limit
        effective_window = self.settings.attempt_window if window is None else window
        entries = [
            at for at in state.attempts.get(bucket, []) if at > now - effective_window
        ]
        if len(entries) >= effective_limit:
            raise AuthFailure(429, "rate_limited")
        state.attempts[bucket] = [*entries, now] if record else entries

    def issue_session(
        self,
        state: AuthState,
        response: Response,
        now: float,
        credential_id: str | None,
        *,
        recovery: bool = False,
        expires: float | None = None,
        verified: float = 0,
    ) -> None:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        absolute = expires or now + (
            self.settings.reauth_seconds if recovery else self.settings.absolute_seconds
        )
        state.sessions[digest(token)] = Session(
            id=uuid4(),
            secret_hash=digest(token),
            csrf_hash=digest(csrf),
            credential_id=credential_id,
            issued=now,
            seen=now,
            expires=absolute,
            verified=verified,
            recovery=recovery,
        )
        response.set_cookie(
            COOKIE,
            token,
            max_age=int(absolute - now),
            secure=True,
            httponly=True,
            samesite="strict",
        )
        response.set_cookie(
            CSRF,
            csrf,
            max_age=int(absolute - now),
            secure=True,
            httponly=False,
            samesite="strict",
        )

    def prune(self, state: AuthState, now: float) -> None:
        state.challenges = {
            key: item for key, item in state.challenges.items() if item.expires > now
        }
        state.sessions = {
            key: item
            for key, item in state.sessions.items()
            if not item.revoked
            and item.expires > now
            and now - item.seen < self.settings.idle_seconds
        }

    async def bootstrap(self, token: str, expires: float) -> None:
        if len(token) < 40 or expires <= time.time():
            raise ValueError("Fresh random setup token required")
        async with self.transaction() as tx:
            if tx.state.owner_id is not None or (
                tx.state.setup_hash is not None and tx.state.setup_expires > time.time()
            ):
                raise ValueError("Setup already initialized")
            tx.state.challenges.clear()
            tx.state.setup_hash = digest(token)
            tx.state.setup_expires = expires

    async def issue_setup_token(self, token: str, expires: float) -> None:
        """Publish the pending setup token on startup while no owner is registered."""
        if len(token) < 40 or expires <= time.time():
            raise ValueError("Fresh random setup token required")
        async with self.transaction() as tx:
            if tx.state.owner_id is not None:
                raise ValueError("Owner already registered")
            tx.state.challenges.clear()
            tx.state.setup_hash = digest(token)
            tx.state.setup_expires = expires


def install_auth(
    app: FastAPI, settings: AuthSettings, store: AuthStore | None = None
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
            authenticated = False
            recovery_pending = False
            try:
                session = service.session(tx.state, request, time.time())
                authenticated = not session.recovery
                recovery_pending = session.recovery
            except HTTPException:
                pass
            return {
                "mode": settings.mode,
                "setup_pending": tx.state.owner_id is None,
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
        pending_audits: list[AuditRecord] = []
        try:
            async with service.transaction() as tx:
                now = time.time()
                context = service.audit_context(tx.state, request, now)
                try:
                    service.rate(tx.state, "auth", now, record=False)
                    result = dispatch(service, tx, action, body, request, response, now)
                except HTTPException as exc:
                    failure = exc
                except (ValueError, KeyError, TypeError) as exc:
                    failure = AuthFailure(401, "invalid_credential")
                    del exc
                if failure is not None and failure.status_code != 429:
                    service.rate(tx.state, "auth", now)
                audit = service.audit_record(
                    tx.state, request, action, now, failure, body=body, context=context
                )
                audit_result = service._record_auth_audit(
                    tx, audit, request, denied=failure is not None
                )
                if audit_result.committed:
                    pending_audits.append(audit_result.record)
                elif failure is None:
                    raise AuthUnavailable
                service.prune(tx.state, now)
        except AuthUnavailable:
            if failure is not None:
                emit_audit_write_failed(domain="auth", action=action, denied=True)
                raise failure from None
            raise
        service._emit_committed_audits(pending_audits)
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


def dispatch(
    service: AuthService,
    tx: AuthTransaction,
    action: str,
    body: dict,
    request: Request,
    response: Response,
    now: float,
) -> dict:
    state, settings = tx.state, service.settings
    if action not in ACTIONS:
        raise HTTPException(404)
    active_credentials = [
        item for item in state.credentials.values() if not item.revoked
    ]
    credentials = [
        AttestedCredentialData(websafe_decode(item.data)) for item in active_credentials
    ]
    if action.endswith("-options"):
        purpose = action.removesuffix("-options")
        binding = ""
        recovery_registration = False
        if purpose == "setup":
            if state.owner_id is not None:
                raise HTTPException(404)
            token = str(body.get("token", ""))
            if state.setup_expires <= now or not secrets.compare_digest(
                state.setup_hash or "", digest(token)
            ):
                raise HTTPException(401)
            binding = state.setup_hash or ""
        elif purpose in ("register", "reauth"):
            session = service.session(state, request, now)
            service.csrf(session, request)
            if purpose == "reauth" and session.recovery:
                raise HTTPException(401)
            binding = session.secret_hash
            recovery_registration = purpose == "register" and session.recovery
            if (
                purpose == "register"
                and not session.recovery
                and now - session.verified >= settings.reauth_seconds
            ):
                raise HTTPException(401)
        elif state.owner_id is None:
            raise AuthFailure(401, "owner_not_registered")
        if len(state.challenges) >= 32:
            raise HTTPException(429)
        if purpose in ("setup", "register"):
            if len(active_credentials) >= 16 and not recovery_registration:
                raise HTTPException(409)
            options, internal = service.server.register_begin(
                PublicKeyCredentialUserEntity(
                    id=(state.owner_id or state.pending_owner_id).bytes,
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
        state.challenges[digest(flow)] = Challenge(
            purpose=cast(Literal["setup", "login", "register", "reauth"], purpose),
            state=internal,
            expires=now + settings.challenge_seconds,
            binding=binding,
        )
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
        challenge = state.challenges.pop(digest(request.cookies.get(FLOW, "")), None)
        if challenge is None or challenge.expires <= now:
            raise AuthFailure(401, "challenge_invalid")
        purpose = challenge.purpose
        session = None
        if purpose in ("register", "reauth"):
            session = service.session(state, request, now)
            service.csrf(session, request)
            if session.secret_hash != challenge.binding:
                raise HTTPException(401)
            if purpose == "reauth" and session.recovery:
                raise HTTPException(401)
        credential_response = body["credential"]
        if purpose in ("setup", "register"):
            if purpose == "setup" and (
                state.owner_id is not None
                or state.setup_expires <= now
                or state.setup_hash != challenge.binding
            ):
                raise HTTPException(401)
            if (
                purpose == "register"
                and session
                and not session.recovery
                and now - session.verified >= settings.reauth_seconds
            ):
                raise HTTPException(401)
            auth_data = service.server.register_complete(
                challenge.state, credential_response
            )
            uv = auth_data.is_user_verified()
            data = auth_data.credential_data
            if data is None:
                raise ValueError("Missing credential")
            identifier = websafe_encode(data.credential_id)
            if identifier in state.credentials:
                raise HTTPException(409)
            state.credentials[identifier] = Credential(
                id=identifier,
                data=websafe_encode(bytes(data)),
                counter=auth_data.counter,
                flags=int(auth_data.flags),
                label=(str(body.get("label") or "").strip() or "Passkey")[:80],
            )
            if purpose == "setup":
                state.owner_id = state.pending_owner_id
                state.setup_hash = None
                state.setup_expires = 0
                state.challenges.clear()
            if session:
                session.revoked = True
            service.issue_session(
                state, response, now, identifier, verified=now if uv else 0
            )
        else:
            credential = service.server.authenticate_complete(
                challenge.state, credentials, credential_response
            )
            item = state.credentials[websafe_encode(credential.credential_id)]
            assertion = AuthenticationResponse.from_dict(credential_response)
            uv = assertion.response.authenticator_data.is_user_verified()
            if purpose == "reauth" and not uv:
                raise HTTPException(401)
            counter = assertion.response.authenticator_data.counter
            if (item.counter or counter) and counter <= item.counter:
                raise HTTPException(401)
            if assertion.response.user_handle not in (
                None,
                state.owner_id.bytes if state.owner_id else None,
            ):
                raise HTTPException(401)
            item.counter = counter
            item.flags = int(assertion.response.authenticator_data.flags)
            if session:
                session.revoked = True
            service.issue_session(
                state,
                response,
                now,
                item.id,
                expires=None
                if session is None or session.recovery
                else session.expires,
                verified=now if uv else 0,
            )
        response.delete_cookie(FLOW, secure=True, httponly=True, samesite="strict")
        return {"ok": True}
    if action == "recover":
        code = str(body.get("code", ""))
        selected = None
        for entry in state.recovery:
            if (
                not entry.used
                and entry.expires > now
                and verify_recovery_code(entry, code)
            ):
                selected = entry
                break
        if selected is None:
            raise HTTPException(401)
        selected.used = True
        for session in state.sessions.values():
            session.revoked = True
        state.challenges.clear()
        service.issue_session(state, response, now, None, recovery=True, verified=0)
        return {"ok": True, "registration_required": True}
    session = service.session(state, request, now)
    service.csrf(session, request)
    if session.recovery:
        raise HTTPException(401)
    if (
        action not in ("sessions", "credentials", "logout", "rotate")
        and now - session.verified >= settings.reauth_seconds
    ):
        raise HTTPException(401)
    if action == "sessions":
        return {
            "items": [
                {
                    "id": str(item.id),
                    "current": item.id == session.id,
                    "issued": item.issued,
                    "seen": item.seen,
                    "expires": item.expires,
                    "credential_id": item.credential_id,
                }
                for item in state.sessions.values()
                if not item.revoked
            ]
        }
    if action == "credentials":
        return {
            "items": [
                {"id": item.id, "label": item.label} for item in active_credentials
            ]
        }
    if action == "recovery-codes":
        codes = [secrets.token_urlsafe(24) for _ in range(8)]
        state.recovery = []
        for code in codes:
            salt = secrets.token_hex(16)
            state.recovery.append(
                Recovery(
                    salt=salt,
                    digest=recovery_digest(salt, code),
                    expires=now + settings.recovery_seconds,
                )
            )
        return {"codes": codes}
    if action == "rotate":
        session.revoked = True
        # Rotation preserves the previous authentication time.
        service.issue_session(
            state,
            response,
            now,
            session.credential_id,
            expires=session.expires,
            verified=session.verified,
        )
    elif action == "revoke-credential":
        selected = state.credentials.get(str(body.get("id", "")))
        if selected is None or selected.revoked:
            raise HTTPException(404)
        if len(active_credentials) <= 1:
            raise HTTPException(409)
        selected.revoked = True
        for item in state.sessions.values():
            if item.credential_id == selected.id:
                item.revoked = True
        if session.revoked:
            response.delete_cookie(
                COOKIE, secure=True, httponly=True, samesite="strict"
            )
            response.delete_cookie(CSRF, secure=True, samesite="strict")
    elif action in ("revoke-all", "revoke-session", "logout"):
        for item in state.sessions.values():
            if (
                action == "revoke-all"
                or (action == "logout" and item.id == session.id)
                or (action == "revoke-session" and str(item.id) == body.get("id"))
            ):
                item.revoked = True
        if session.revoked:
            response.delete_cookie(
                COOKIE, secure=True, httponly=True, samesite="strict"
            )
            response.delete_cookie(CSRF, secure=True, samesite="strict")
    return {"ok": True}
