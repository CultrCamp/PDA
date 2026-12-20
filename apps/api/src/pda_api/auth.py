"""Passkey authentication for a single owner (FR-12/26/27)."""

import hashlib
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

COOKIE = "__Host-pda-session"
FLOW = "__Host-pda-ceremony"
CSRF = "__Host-pda-csrf"
logger = logging.getLogger(__name__)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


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
    def __init__(self, settings: AuthSettings, store: AuthStore | None) -> None:
        self.settings = settings
        self.store = store
        self.server = Fido2Server(
            PublicKeyCredentialRpEntity(
                id=urlsplit(settings.origin).hostname, name="AI Companion"
            ),
            verify_origin=lambda origin: origin == settings.origin,
            verify_top_origin=reject_cross_origin,
            timeout=settings.challenge_seconds * 1000,
        )

    def boundary(self, request: Request | WebSocket, *, mutation: bool = False) -> None:
        scheme = "wss" if isinstance(request, WebSocket) else "https"
        expected = urlsplit(self.settings.origin)
        if (
            request.url.scheme != scheme
            or request.headers.get("host") != expected.netloc
        ):
            raise HTTPException(403)
        origin = request.headers.get("origin")
        if (origin is not None and origin != self.settings.origin) or (
            mutation and origin is None
        ):
            raise HTTPException(403)
        if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            raise HTTPException(403)

    def transaction(self):
        if self.store is None:
            raise AuthUnavailable
        return self.store.transaction()

    def session(
        self, state: AuthState, request: Request | WebSocket, now: float
    ) -> Session:
        session = state.sessions.get(digest(request.cookies.get(COOKIE, "")))
        if (
            session is None
            or session.revoked
            or session.expires <= now
            or now - session.seen >= self.settings.idle_seconds
        ):
            raise HTTPException(401)
        return session

    async def authorize(
        self, request: Request | WebSocket, *, revalidate: bool = False
    ) -> UUID:
        mutation = isinstance(request, WebSocket) or request.method not in (
            "GET",
            "HEAD",
        )
        self.boundary(request, mutation=mutation)
        failure = None
        owner_id = None
        async with self.transaction() as tx:
            now = time.time()
            try:
                if tx.state.owner_id is None:
                    raise HTTPException(401)
                if self.settings.mode == "disabled":
                    if not revalidate:
                        self.rate(tx.state, "disabled", now)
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
            if not revalidate or failure:
                tx.audit.append(
                    Audit(
                        event="disabled_access"
                        if self.settings.mode == "disabled"
                        else "session_access",
                        outcome="denied" if failure else "ok",
                        trace_id=getattr(request.state, "trace_id", uuid4()),
                        at=now,
                    )
                )
        if failure:
            raise failure
        if owner_id is None:
            raise HTTPException(401)
        return owner_id

    def csrf(self, session: Session, request: Request) -> None:
        if not secrets.compare_digest(
            session.csrf_hash, digest(request.headers.get("x-csrf-token", ""))
        ):
            raise HTTPException(403)

    def rate(self, state: AuthState, bucket: str, now: float) -> None:
        entries = [
            at
            for at in state.attempts.get(bucket, [])
            if at > now - self.settings.attempt_window
        ]
        if len(entries) >= self.settings.attempt_limit:
            raise HTTPException(429)
        state.attempts[bucket] = [*entries, now]

    def issue_session(
        self,
        state: AuthState,
        response: Response,
        now: float,
        credential_id: str | None,
        *,
        recovery: bool = False,
        expires: float | None = None,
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
            verified=now if not recovery else 0,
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


def install_auth(
    app: FastAPI, settings: AuthSettings, store: AuthStore | None = None
) -> AuthService:
    service = AuthService(settings, store)
    app.state.auth = service
    if settings.mode == "disabled":
        logger.warning(
            "Application authentication explicitly DISABLED; protect ingress. Tool DENY and approvals remain enforced."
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
        service.boundary(request)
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
        service.boundary(request, mutation=True)
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(422) from None
        if not isinstance(body, dict) or len(str(body)) > 32768:
            raise HTTPException(422)
        result = {}
        failure = None
        async with service.transaction() as tx:
            now = time.time()
            service.prune(tx.state, now)
            try:
                service.rate(tx.state, "auth", now)
                result = dispatch(service, tx, action, body, request, response, now)
            except HTTPException as exc:
                failure = exc
            except (ValueError, KeyError, TypeError) as exc:
                failure = HTTPException(401)
                del exc
            tx.audit.append(
                Audit(
                    event=action if action in ACTIONS else "unknown",
                    outcome="denied" if failure else "ok",
                    trace_id=getattr(request.state, "trace_id", uuid4()),
                    at=now,
                )
            )
        if failure:
            raise failure
        return result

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
            binding = session.secret_hash
            if (
                purpose == "register"
                and not session.recovery
                and now - session.verified >= settings.reauth_seconds
            ):
                raise HTTPException(401)
        elif state.owner_id is None:
            raise HTTPException(401)
        if len(state.challenges) >= 32:
            raise HTTPException(429)
        if purpose in ("setup", "register"):
            if len(active_credentials) >= 16:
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
                user_verification=UserVerificationRequirement.REQUIRED,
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
            raise HTTPException(401)
        purpose = challenge.purpose
        session = None
        if purpose in ("register", "reauth"):
            session = service.session(state, request, now)
            service.csrf(session, request)
            if session.secret_hash != challenge.binding:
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
                label=str(body.get("label", "Passkey"))[:80],
            )
            if purpose == "setup":
                state.owner_id = state.pending_owner_id
                state.setup_hash = None
                state.setup_expires = 0
                state.challenges.clear()
            if session:
                session.revoked = True
            service.issue_session(state, response, now, identifier)
        else:
            credential = service.server.authenticate_complete(
                challenge.state, credentials, credential_response
            )
            item = state.credentials[websafe_encode(credential.credential_id)]
            assertion = AuthenticationResponse.from_dict(credential_response)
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
                expires=session.expires if session else None,
            )
        response.delete_cookie(FLOW, secure=True, httponly=True, samesite="strict")
        return {"ok": True}
    if action == "recover":
        code = str(body.get("code", ""))
        selected = None
        for entry in state.recovery:
            if (
                secrets.compare_digest(entry.digest, digest(entry.salt + code))
                and not entry.used
                and entry.expires > now
            ):
                selected = entry
        if selected is None:
            raise HTTPException(401)
        selected.used = True
        for session in state.sessions.values():
            session.revoked = True
        state.challenges.clear()
        service.issue_session(state, response, now, None, recovery=True)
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
                    digest=digest(salt + code),
                    expires=now + settings.recovery_seconds,
                )
            )
        return {"codes": codes}
    if action == "rotate":
        session.revoked = True
        service.issue_session(
            state, response, now, session.credential_id, expires=session.expires
        )
        # Rotation preserves the previous authentication time.
        for item in state.sessions.values():
            if item.issued == now and not item.revoked:
                item.verified = session.verified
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
    elif action in ("revoke-all", "revoke-session", "logout"):
        for item in state.sessions.values():
            if (
                action == "revoke-all"
                or (action == "logout" and item.id == session.id)
                or str(item.id) == body.get("id")
            ):
                item.revoked = True
        if session.revoked:
            response.delete_cookie(
                COOKIE, secure=True, httponly=True, samesite="strict"
            )
            response.delete_cookie(CSRF, secure=True, samesite="strict")
    return {"ok": True}
