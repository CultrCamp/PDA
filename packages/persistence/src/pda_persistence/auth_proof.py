"""Request-scoped Device Proof (JWS ES256) verification and ``jti`` replay store.

Implements the verification contract from ADR-037 and issue #471:

* Compact JWS with protected header ``typ``, ``alg=ES256`` and ``kid``.
* ES256 signature over the signing input using the stored P-256 public JWK.
* Exact ``aud``, ``htm`` and ``htu`` matching plus an ``iat`` freshness window.
* ``did`` / ``sid`` binding to the resolved device and session.
* Single-use ``jti`` recorded by its SHA-256 hex digest in PostgreSQL (never
  Redis, never the raw value) for at least the accepted ``iat`` window.
* Optional single-use challenge binding and device/key rate limiting.

Storage failures are fail-closed: ``JtiReplayStore`` operations translate
SQLAlchemy/connection errors to ``AuthUnavailable`` and the verifier returns
``auth_unavailable`` instead of accepting the proof. Audit records contain
only structured reason codes and identifiers; raw ``jti``, hashes, challenge
values, signatures and key material are never included or logged.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import math
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_devices import (
    DeviceKeyRecord,
    DeviceRecord,
    is_device_trust_active,
)
from pda_persistence.auth_sessions import SessionRecord
from pda_persistence.db import affected_rows, session_scope
from pda_persistence.schema import auth_proof_jti

DEVICE_PROOF_TYP = "pda-device-proof+jwt"
DEFAULT_IAT_WINDOW_SECONDS = 60
DEFAULT_JTI_RETENTION_SECONDS = 300
JTI_PRUNE_INTERVAL_SECONDS = 60

_MIN_JTI_LENGTH = 16
_MIN_JTI_DISTINCT = 8
_MIN_JTI_BYTES = 16
_SHA256_HEX_LENGTH = 64
_B64URL_PATTERN = re.compile(r"^[A-Za-z0-9_-]*$")
_DB_ERRORS = (SQLAlchemyError, OSError, TimeoutError)
_UNAVAILABLE_ERRORS = (AuthUnavailable, *_DB_ERRORS)

DeviceProofErrorCode = Literal[
    "device_proof_required",
    "device_proof_invalid",
    "device_revoked",
    "device_trust_expired",
    "auth_unavailable",
]


@dataclass(frozen=True, slots=True)
class DeviceProofAuditRecord:
    """Structured audit event; intentionally excludes secret proof material."""

    event: str
    outcome: Literal["ok", "denied"]
    occurred_at: datetime
    error_code: str | None = None
    reason: str | None = None
    device_id: UUID | None = None
    session_id: UUID | None = None
    key_id: str | None = None


@dataclass(frozen=True, slots=True)
class DeviceProofResult:
    ok: bool
    error_code: DeviceProofErrorCode | None
    audit_reason: str
    audit: DeviceProofAuditRecord
    device: DeviceRecord | None = None
    device_key: DeviceKeyRecord | None = None
    session: SessionRecord | None = None


@dataclass(frozen=True, slots=True)
class DeviceProofRateLimitContext:
    device_id: UUID
    key_id: str
    now: datetime
    reason: str


@dataclass(frozen=True, slots=True)
class DeviceProofChallengeContext:
    """Challenge binding passed to the caller's atomic consumer."""

    challenge: str
    challenge_hash: str
    purpose: str | None
    device_id: UUID
    session_id: UUID | None
    now: datetime


RateLimiter = Callable[[DeviceProofRateLimitContext], Awaitable[bool]]
ChallengeConsumer = Callable[[DeviceProofChallengeContext], Awaitable[bool]]
AuditSink = Callable[[DeviceProofAuditRecord], Awaitable[None]]


class DeviceProofLookup(Protocol):
    """Read-only lookups required by the verifier."""

    async def get_device_key_by_key_id(self, key_id: str) -> DeviceKeyRecord | None: ...

    async def get_device(self, device_id: UUID) -> DeviceRecord | None: ...

    async def get_session(self, session_id: UUID) -> SessionRecord | None: ...


class JtiReplayStore(Protocol):
    """Shared single-use ``jti`` store; fail-closed when unavailable."""

    async def record_jti(
        self,
        *,
        jti_hash: str,
        device_id: UUID,
        now: datetime,
        retention_seconds: int = DEFAULT_JTI_RETENTION_SECONDS,
    ) -> bool: ...

    async def prune_expired_jti(self, *, now: datetime) -> int: ...


def hash_jti(jti: str) -> str:
    """Return the SHA-256 hex digest stored for a ``jti``."""
    return hashlib.sha256(jti.encode("utf-8")).hexdigest()


def hash_challenge(challenge: str) -> str:
    """Return the SHA-256 hex digest used for challenge matching."""
    return hashlib.sha256(challenge.encode("utf-8")).hexdigest()


def _validate_jti_hash(jti_hash: str) -> None:
    if (
        not isinstance(jti_hash, str)
        or len(jti_hash) != _SHA256_HEX_LENGTH
        or any(char not in "0123456789abcdef" for char in jti_hash)
    ):
        raise ValueError("jti_hash must be a lowercase SHA-256 hex digest")


def _validate_retention(retention_seconds: int) -> None:
    if isinstance(retention_seconds, bool) or retention_seconds <= 0:
        raise ValueError("retention_seconds must be a positive integer")


# ---------------------------------------------------------------------------
# PostgreSQL ``auth_proof_jti`` operations
# ---------------------------------------------------------------------------


class PostgresJtiReplayOps:
    """Replay operations bound to one caller-owned AsyncSession."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record_jti(
        self,
        *,
        jti_hash: str,
        device_id: UUID,
        now: datetime,
        retention_seconds: int = DEFAULT_JTI_RETENTION_SECONDS,
    ) -> bool:
        _validate_jti_hash(jti_hash)
        _validate_retention(retention_seconds)
        expires_at = now + timedelta(seconds=retention_seconds)
        statement = (
            insert(auth_proof_jti)
            .values(
                jti_hash=jti_hash,
                device_id=device_id,
                occurred_at=now,
                expires_at=expires_at,
            )
            .on_conflict_do_nothing(index_elements=["jti_hash"])
            .returning(auth_proof_jti.c.jti_hash)
        )
        try:
            inserted = await self._session.scalar(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return inserted is not None

    async def prune_expired_jti(self, *, now: datetime) -> int:
        statement = delete(auth_proof_jti).where(auth_proof_jti.c.expires_at <= now)
        try:
            result = await self._session.execute(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return affected_rows(result)


class PostgresJtiReplayStore:
    """Transaction boundary around :class:`PostgresJtiReplayOps`."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[PostgresJtiReplayOps]:
        try:
            async with session_scope(self._sessions) as session, session.begin():
                yield PostgresJtiReplayOps(session)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc

    async def record_jti(
        self,
        *,
        jti_hash: str,
        device_id: UUID,
        now: datetime,
        retention_seconds: int = DEFAULT_JTI_RETENTION_SECONDS,
    ) -> bool:
        async with self.transaction() as ops:
            return await ops.record_jti(
                jti_hash=jti_hash,
                device_id=device_id,
                now=now,
                retention_seconds=retention_seconds,
            )

    async def prune_expired_jti(self, *, now: datetime) -> int:
        async with self.transaction() as ops:
            return await ops.prune_expired_jti(now=now)


# ---------------------------------------------------------------------------
# In-memory replay store (contract parity for tests; never a production store)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _MemoryJtiEntry:
    device_id: UUID
    occurred_at: datetime
    expires_at: datetime


@dataclass
class _MemoryJtiState:
    entries: dict[str, _MemoryJtiEntry] = field(default_factory=dict)


class MemoryJtiReplayOps:
    """In-memory operations with the same semantics as PostgreSQL."""

    def __init__(self, state: _MemoryJtiState | None = None) -> None:
        self._state = state if state is not None else _MemoryJtiState()

    async def record_jti(
        self,
        *,
        jti_hash: str,
        device_id: UUID,
        now: datetime,
        retention_seconds: int = DEFAULT_JTI_RETENTION_SECONDS,
    ) -> bool:
        _validate_jti_hash(jti_hash)
        _validate_retention(retention_seconds)
        if jti_hash in self._state.entries:
            return False
        self._state.entries[jti_hash] = _MemoryJtiEntry(
            device_id=device_id,
            occurred_at=now,
            expires_at=now + timedelta(seconds=retention_seconds),
        )
        return True

    async def prune_expired_jti(self, *, now: datetime) -> int:
        expired = [
            key for key, entry in self._state.entries.items() if entry.expires_at <= now
        ]
        for key in expired:
            del self._state.entries[key]
        return len(expired)


class MemoryJtiReplayStore:
    """Process-local replay store with an outage switch for fail-closed tests."""

    def __init__(self) -> None:
        self.available = True
        self._state = _MemoryJtiState()
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[MemoryJtiReplayOps]:
        if not self.available:
            raise AuthUnavailable
        async with self._lock:
            snapshot = deepcopy(self._state)
            try:
                yield MemoryJtiReplayOps(self._state)
            except BaseException:
                self._state = snapshot
                raise

    async def record_jti(
        self,
        *,
        jti_hash: str,
        device_id: UUID,
        now: datetime,
        retention_seconds: int = DEFAULT_JTI_RETENTION_SECONDS,
    ) -> bool:
        async with self.transaction() as ops:
            return await ops.record_jti(
                jti_hash=jti_hash,
                device_id=device_id,
                now=now,
                retention_seconds=retention_seconds,
            )

    async def prune_expired_jti(self, *, now: datetime) -> int:
        async with self.transaction() as ops:
            return await ops.prune_expired_jti(now=now)


# ---------------------------------------------------------------------------
# Compact JWS helpers
# ---------------------------------------------------------------------------


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode_strict(value: str) -> bytes:
    if not _B64URL_PATTERN.fullmatch(value) or len(value) % 4 == 1:
        raise ValueError("invalid base64url segment")
    padding = "=" * (-len(value) % 4)
    try:
        return base64.b64decode(value + padding, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid base64url segment") from exc


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"unsupported JSON constant: {value}")


def _parse_json_object(data: bytes) -> dict[str, Any] | None:
    try:
        parsed = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except UnicodeDecodeError, ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def public_key_to_jwk(public_key: ec.EllipticCurvePublicKey) -> dict[str, str]:
    """Encode a P-256 public key as a WebCrypto-style JWK."""
    numbers = public_key.public_numbers()
    return {
        "kty": "EC",
        "crv": "P-256",
        "x": _b64url_encode(numbers.x.to_bytes(32, "big")),
        "y": _b64url_encode(numbers.y.to_bytes(32, "big")),
    }


def _load_public_key(
    jwk: Mapping[str, Any],
) -> ec.EllipticCurvePublicKey | None:
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        return None
    if "d" in jwk:
        return None
    x_value = jwk.get("x")
    y_value = jwk.get("y")
    if not isinstance(x_value, str) or not isinstance(y_value, str):
        return None
    try:
        x_bytes = _b64url_decode_strict(x_value)
        y_bytes = _b64url_decode_strict(y_value)
    except ValueError:
        return None
    if len(x_bytes) != 32 or len(y_bytes) != 32:
        return None
    try:
        return ec.EllipticCurvePublicNumbers(
            int.from_bytes(x_bytes, "big"),
            int.from_bytes(y_bytes, "big"),
            ec.SECP256R1(),
        ).public_key()
    except ValueError:
        return None


def _verify_es256(
    public_key: ec.EllipticCurvePublicKey,
    signing_input: bytes,
    signature: bytes,
) -> bool:
    if len(signature) != 64:
        return False
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:], "big")
    if r <= 0 or s <= 0:
        return False
    der_signature = encode_dss_signature(r, s)
    try:
        public_key.verify(
            der_signature,
            signing_input,
            ec.ECDSA(hashes.SHA256()),
        )
    except InvalidSignature:
        return False
    return True


def sign_device_proof(
    private_key: ec.EllipticCurvePrivateKey,
    *,
    kid: str,
    claims: Mapping[str, Any],
    typ: str = DEVICE_PROOF_TYP,
    alg: str = "ES256",
) -> str:
    """Create a compact JWS Device Proof (helper for clients and tests)."""
    header = {"typ": typ, "alg": alg, "kid": kid}
    header_b64 = _b64url_encode(
        json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    payload_b64 = _b64url_encode(
        json.dumps(dict(claims), separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    der_signature = private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_signature)
    signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header_b64}.{payload_b64}.{_b64url_encode(signature)}"


def _parse_uuid(value: Any) -> UUID | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _jti_has_sufficient_entropy(jti: str) -> bool:
    if len(jti) < _MIN_JTI_LENGTH or len(set(jti)) < _MIN_JTI_DISTINCT:
        return False
    try:
        decoded = _b64url_decode_strict(jti)
    except ValueError:
        return len(jti.encode("utf-8")) >= _MIN_JTI_BYTES
    return len(decoded) >= _MIN_JTI_BYTES


# ---------------------------------------------------------------------------
# Verifier
# ---------------------------------------------------------------------------


async def verify_device_proof(
    *,
    proof: str | None,
    expected_aud: str,
    expected_htm: str,
    expected_htu: str,
    now: datetime,
    lookup: DeviceProofLookup,
    replay_store: JtiReplayStore,
    expected_session_id: UUID | None = None,
    allow_sessionless: bool = False,
    allow_pending_device: bool = False,
    allow_grace_key: bool = True,
    iat_window_seconds: int = DEFAULT_IAT_WINDOW_SECONDS,
    jti_retention_seconds: int = DEFAULT_JTI_RETENTION_SECONDS,
    challenge_purpose: str | None = None,
    expected_challenge_hash: str | None = None,
    consume_challenge: ChallengeConsumer | None = None,
    rate_limiter: RateLimiter | None = None,
    audit: AuditSink | None = None,
) -> DeviceProofResult:
    """Verify one request Device Proof and record its ``jti`` replay hash.

    The verification order follows ADR-037 and issue #471: format/header,
    active device key, device trust, session binding, signature, request
    binding, freshness, replay, then optional challenge consumption. Every
    outcome emits a structured :class:`DeviceProofAuditRecord`; failure codes
    are generic and never expose the internal reason to clients.
    """
    if iat_window_seconds < 0:
        raise ValueError("iat_window_seconds must be non-negative")
    _validate_retention(jti_retention_seconds)
    if expected_session_id is None and not allow_sessionless:
        raise ValueError(
            "expected_session_id is required unless allow_sessionless=True"
        )

    async def finish(
        *,
        ok: bool,
        error_code: DeviceProofErrorCode | None,
        reason: str,
        device: DeviceRecord | None = None,
        key: DeviceKeyRecord | None = None,
        session: SessionRecord | None = None,
    ) -> DeviceProofResult:
        final_reason = reason
        if (
            not ok
            and rate_limiter is not None
            and device is not None
            and key is not None
        ):
            try:
                allowed = await rate_limiter(
                    DeviceProofRateLimitContext(
                        device_id=device.id,
                        key_id=key.key_id,
                        now=now,
                        reason=reason,
                    )
                )
            except _UNAVAILABLE_ERRORS:
                allowed = False
            if not allowed:
                final_reason = "rate_limited"
        record = DeviceProofAuditRecord(
            event="device_proof",
            outcome="ok" if ok else "denied",
            occurred_at=now,
            error_code=error_code,
            reason=final_reason,
            device_id=device.id if device is not None else None,
            session_id=session.id if session is not None else None,
            key_id=key.key_id if key is not None else None,
        )
        if audit is not None:
            await audit(record)
        return DeviceProofResult(
            ok=ok,
            error_code=error_code,
            audit_reason=final_reason,
            audit=record,
            device=device,
            device_key=key,
            session=session,
        )

    async def deny(
        *,
        error_code: DeviceProofErrorCode = "device_proof_invalid",
        reason: str,
        device: DeviceRecord | None = None,
        key: DeviceKeyRecord | None = None,
        session: SessionRecord | None = None,
    ) -> DeviceProofResult:
        return await finish(
            ok=False,
            error_code=error_code,
            reason=reason,
            device=device,
            key=key,
            session=session,
        )

    if not isinstance(proof, str) or not proof.strip():
        return await deny(error_code="device_proof_required", reason="missing_proof")

    segments = proof.split(".")
    if len(segments) != 3 or any(not segment for segment in segments):
        return await deny(reason="malformed_jws")
    header_b64, payload_b64, signature_b64 = segments
    try:
        header_bytes = _b64url_decode_strict(header_b64)
        payload_bytes = _b64url_decode_strict(payload_b64)
        signature_bytes = _b64url_decode_strict(signature_b64)
    except ValueError:
        return await deny(reason="malformed_jws")

    header = _parse_json_object(header_bytes)
    if header is None:
        return await deny(reason="malformed_header")
    payload = _parse_json_object(payload_bytes)
    if payload is None:
        return await deny(reason="malformed_payload")

    if header.get("typ") != DEVICE_PROOF_TYP:
        return await deny(reason="invalid_typ")
    if header.get("alg") != "ES256":
        return await deny(reason="unsupported_alg")
    if "crit" in header:
        return await deny(reason="unsupported_header")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        return await deny(reason="missing_kid")

    # 2. Resolve the device key and reject revoked, retired or expired keys.
    try:
        key = await lookup.get_device_key_by_key_id(kid)
    except _UNAVAILABLE_ERRORS:
        return await deny(error_code="auth_unavailable", reason="store_unavailable")
    if key is None or key.key_id != kid:
        return await deny(reason="unknown_key")
    if key.algorithm != "ES256":
        return await deny(reason="unsupported_key_algorithm", key=key)
    if key.revoked_at is not None:
        return await deny(reason="key_revoked", key=key)
    if key.expires_at is not None and key.expires_at <= now:
        return await deny(reason="key_expired", key=key)
    if key.retired_at is not None and not allow_grace_key:
        return await deny(reason="key_retired", key=key)

    # 3. Resolve the device and enforce trust state.
    try:
        device = await lookup.get_device(key.device_id)
    except _UNAVAILABLE_ERRORS:
        return await deny(
            error_code="auth_unavailable", reason="store_unavailable", key=key
        )
    if device is None:
        return await deny(reason="device_missing", key=key)
    if device.revoked_at is not None or device.trust_state == "revoked":
        return await deny(
            error_code="device_revoked", reason="device_revoked", device=device, key=key
        )
    if allow_pending_device:
        trust_expired = device.trust_state == "expired" or (
            device.trust_state == "trusted"
            and device.trust_expires_at is not None
            and device.trust_expires_at <= now
        )
        if trust_expired:
            return await deny(
                error_code="device_trust_expired",
                reason="device_trust_expired",
                device=device,
                key=key,
            )
    elif not is_device_trust_active(device, now=now):
        if device.trust_state == "expired" or (
            device.trust_expires_at is not None and device.trust_expires_at <= now
        ):
            return await deny(
                error_code="device_trust_expired",
                reason="device_trust_expired",
                device=device,
                key=key,
            )
        return await deny(reason="device_not_trusted", device=device, key=key)

    # 4. Device and session binding.
    did = _parse_uuid(payload.get("did"))
    if did is None or did != device.id:
        return await deny(reason="device_mismatch", device=device, key=key)

    session: SessionRecord | None = None
    sid_value = payload.get("sid")
    if expected_session_id is not None:
        sid = _parse_uuid(sid_value)
        if sid is None or sid != expected_session_id:
            return await deny(reason="session_mismatch", device=device, key=key)
        try:
            session = await lookup.get_session(expected_session_id)
        except _UNAVAILABLE_ERRORS:
            return await deny(
                error_code="auth_unavailable",
                reason="store_unavailable",
                device=device,
                key=key,
            )
        if session is None:
            return await deny(reason="session_missing", device=device, key=key)
        if session.revoked_at is not None:
            return await deny(reason="session_revoked", device=device, key=key)
        if now >= session.absolute_expires_at:
            return await deny(reason="session_expired", device=device, key=key)
        if session.device_id != device.id:
            return await deny(reason="session_device_mismatch", device=device, key=key)
    elif sid_value is not None and _parse_uuid(sid_value) is None:
        return await deny(reason="session_mismatch", device=device, key=key)

    # 5. ES256 signature verification over the original signing input.
    public_key = _load_public_key(key.public_key_jwk)
    if public_key is None:
        return await deny(reason="invalid_public_key", device=device, key=key)
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    if not _verify_es256(public_key, signing_input, signature_bytes):
        return await deny(
            reason="signature_invalid", device=device, key=key, session=session
        )

    # 6. Exact request binding.
    if payload.get("aud") != expected_aud:
        return await deny(
            reason="aud_mismatch", device=device, key=key, session=session
        )
    htm = payload.get("htm")
    if not isinstance(htm, str) or htm != htm.upper() or htm != expected_htm.upper():
        return await deny(
            reason="htm_mismatch", device=device, key=key, session=session
        )
    htu = payload.get("htu")
    if not isinstance(htu, str) or "#" in htu or htu != expected_htu:
        return await deny(
            reason="htu_mismatch", device=device, key=key, session=session
        )

    # 7. Freshness window.
    iat = payload.get("iat")
    if isinstance(iat, bool) or not isinstance(iat, (int, float)):
        return await deny(reason="iat_invalid", device=device, key=key, session=session)
    try:
        iat_value = float(iat)
    except OverflowError:
        return await deny(
            reason="iat_out_of_range", device=device, key=key, session=session
        )
    if not math.isfinite(iat_value):
        return await deny(reason="iat_invalid", device=device, key=key, session=session)
    if abs(iat_value - now.timestamp()) > iat_window_seconds:
        return await deny(
            reason="iat_out_of_window", device=device, key=key, session=session
        )

    # 8. Single-use jti recorded by hash in the shared PostgreSQL store.
    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        return await deny(reason="jti_missing", device=device, key=key, session=session)
    if not _jti_has_sufficient_entropy(jti):
        return await deny(
            reason="jti_insufficient_entropy",
            device=device,
            key=key,
            session=session,
        )
    try:
        recorded = await replay_store.record_jti(
            jti_hash=hash_jti(jti),
            device_id=device.id,
            now=now,
            retention_seconds=jti_retention_seconds,
        )
    except _UNAVAILABLE_ERRORS:
        return await deny(
            error_code="auth_unavailable",
            reason="store_unavailable",
            device=device,
            key=key,
            session=session,
        )
    if not recorded:
        return await deny(
            reason="jti_replayed", device=device, key=key, session=session
        )

    # 9. Optional challenge binding and atomic single-use consumption.
    challenge_required = (
        expected_challenge_hash is not None
        or consume_challenge is not None
        or challenge_purpose is not None
    )
    ch = payload.get("ch")
    if challenge_required:
        if not isinstance(ch, str) or not ch:
            return await deny(
                reason="challenge_missing",
                device=device,
                key=key,
                session=session,
            )
        challenge_hash = hash_challenge(ch)
        if expected_challenge_hash is not None and not hmac.compare_digest(
            challenge_hash, expected_challenge_hash
        ):
            return await deny(
                reason="challenge_mismatch",
                device=device,
                key=key,
                session=session,
            )
        if consume_challenge is not None:
            try:
                accepted = await consume_challenge(
                    DeviceProofChallengeContext(
                        challenge=ch,
                        challenge_hash=challenge_hash,
                        purpose=challenge_purpose,
                        device_id=device.id,
                        session_id=session.id if session is not None else None,
                        now=now,
                    )
                )
            except _UNAVAILABLE_ERRORS:
                return await deny(
                    error_code="auth_unavailable",
                    reason="store_unavailable",
                    device=device,
                    key=key,
                    session=session,
                )
            if not accepted:
                return await deny(
                    reason="challenge_rejected",
                    device=device,
                    key=key,
                    session=session,
                )
    elif ch is not None and not isinstance(ch, str):
        return await deny(
            reason="challenge_invalid", device=device, key=key, session=session
        )

    return await finish(
        ok=True,
        error_code=None,
        reason="ok",
        device=device,
        key=key,
        session=session,
    )
