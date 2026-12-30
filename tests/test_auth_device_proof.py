"""Device Proof (JWS ES256) verifier and jti replay store tests (#471)."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from alembic import command
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import SQLAlchemyError

from pda_persistence.alembic_runner import apply_migrations, migration_config
from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_devices import (
    DeviceKeyRecord,
    DeviceRecord,
    MemoryDeviceRevocationStore,
    NewDevice,
    NewDeviceKey,
    PostgresDeviceRevocationStore,
)
from pda_persistence.auth_proof import (
    DEVICE_PROOF_TYP,
    DeviceProofAuditRecord,
    DeviceProofChallengeContext,
    DeviceProofRateLimitContext,
    MemoryJtiReplayStore,
    PostgresJtiReplayOps,
    PostgresJtiReplayStore,
    hash_challenge,
    hash_jti,
    public_key_to_jwk,
    sign_device_proof,
    verify_device_proof,
)
from pda_persistence.auth_sessions import (
    MemorySessionTokenStore,
    NewSession,
    NewSessionToken,
    SessionRecord,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.schema import auth_proof_jti

T0 = datetime(2026, 1, 1, tzinfo=UTC)
ORIGIN = "https://assistant.example.test"
HTU = "https://assistant.example.test/api/v1/example?x=1"
PREVIOUS_REVISION = "c4a9e2f7b1d6"

_DEFAULT = object()


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


class _MemoryLookup:
    def __init__(
        self,
        devices: MemoryDeviceRevocationStore,
        sessions: MemorySessionTokenStore,
    ) -> None:
        self._devices = devices
        self._sessions = sessions

    async def get_device_key_by_key_id(self, key_id: str) -> DeviceKeyRecord | None:
        async with self._devices.transaction() as ops:
            return await ops.get_device_key_by_key_id(key_id)

    async def get_device(self, device_id: UUID) -> DeviceRecord | None:
        async with self._devices.transaction() as ops:
            return await ops.get_device(device_id)

    async def get_session(self, session_id: UUID) -> SessionRecord | None:
        async with self._sessions.transaction() as ops:
            return await ops.lock_session(session_id)


@dataclass
class _Environment:
    devices: MemoryDeviceRevocationStore
    sessions: MemorySessionTokenStore
    lookup: _MemoryLookup
    owner_id: UUID
    device_id: UUID
    key_pk: UUID
    key_id: str
    session_id: UUID
    private_key: ec.EllipticCurvePrivateKey
    jwk: dict[str, str]


async def _seed(
    *,
    trust_state: str = "trusted",
    trust_expires_at: datetime | None = None,
    key_expires_at: datetime | None = None,
    session_expires_at: datetime | None = None,
    session_device_id: UUID | None = None,
) -> _Environment:
    devices = MemoryDeviceRevocationStore()
    sessions = MemorySessionTokenStore()
    owner_id = uuid4()
    device_id = uuid4()
    key_pk = uuid4()
    key_id = "device-key-1"
    session_id = uuid4()
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk = public_key_to_jwk(private_key.public_key())
    async with devices.transaction() as ops:
        assert await ops.create_owner(owner_id, now=T0)
        await ops.insert_device(
            NewDevice(
                id=device_id,
                owner_id=owner_id,
                name="Phone",
                client_type="browser",
                created_at=T0,
                trust_state=trust_state,
                trust_established_at=T0 if trust_state == "trusted" else None,
                trust_expires_at=trust_expires_at,
                capabilities={},
            )
        )
        assert await ops.insert_device_key(
            NewDeviceKey(
                id=key_pk,
                device_id=device_id,
                key_id=key_id,
                public_key_jwk=jwk,
                created_at=T0,
                expires_at=key_expires_at,
            )
        )
    async with sessions.transaction() as ops:
        await ops.create_session(
            session=NewSession(
                id=session_id,
                owner_id=owner_id,
                auth_method="passkey",
                issued_at=T0,
                last_activity_at=T0,
                absolute_expires_at=session_expires_at or T0 + timedelta(hours=1),
                device_id=session_device_id
                if session_device_id is not None
                else device_id,
                binding_level=1,
            ),
            token=NewSessionToken(
                id=uuid4(),
                token_hash=f"token-{uuid4().hex}",
                csrf_hash=f"csrf-{uuid4().hex}",
                issued_at=T0,
            ),
        )
    return _Environment(
        devices=devices,
        sessions=sessions,
        lookup=_MemoryLookup(devices, sessions),
        owner_id=owner_id,
        device_id=device_id,
        key_pk=key_pk,
        key_id=key_id,
        session_id=session_id,
        private_key=private_key,
        jwk=jwk,
    )


def _claims(
    env: _Environment, *, now: datetime = T0, **overrides: Any
) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "aud": ORIGIN,
        "htm": "POST",
        "htu": HTU,
        "iat": int(now.timestamp()),
        "jti": secrets.token_urlsafe(24),
        "did": str(env.device_id),
        "sid": str(env.session_id),
    }
    claims.update(overrides)
    return claims


def _token(
    env: _Environment,
    claims: dict[str, Any],
    *,
    key: ec.EllipticCurvePrivateKey | None = None,
    kid: str | None = None,
    typ: str = DEVICE_PROOF_TYP,
    alg: str = "ES256",
) -> str:
    return sign_device_proof(
        key if key is not None else env.private_key,
        kid=env.key_id if kid is None else kid,
        claims=claims,
        typ=typ,
        alg=alg,
    )


async def _verify(
    env: _Environment,
    proof: str | None,
    *,
    now: datetime = T0,
    replay_store: Any = None,
    audit: Callable[[DeviceProofAuditRecord], Awaitable[None]] | None = None,
    expected_session_id: Any = _DEFAULT,
    **kwargs: Any,
):
    return await verify_device_proof(
        proof=proof,
        expected_aud=ORIGIN,
        expected_htm="POST",
        expected_htu=HTU,
        now=now,
        lookup=env.lookup,
        replay_store=replay_store
        if replay_store is not None
        else MemoryJtiReplayStore(),
        expected_session_id=env.session_id
        if expected_session_id is _DEFAULT
        else expected_session_id,
        audit=audit,
        **kwargs,
    )


def test_valid_es256_proof_passes_with_webcrypto_jwk() -> None:
    async def exercise() -> None:
        env = await _seed()
        assert env.jwk["kty"] == "EC"
        assert env.jwk["crv"] == "P-256"
        assert "d" not in env.jwk
        audits: list[DeviceProofAuditRecord] = []

        async def sink(record: DeviceProofAuditRecord) -> None:
            audits.append(record)

        for now, iat_offset in ((T0, 0), (T0, -60), (T0, 60)):
            claims = _claims(env, now=now, iat=int(now.timestamp()) + iat_offset)
            result = await _verify(env, _token(env, claims), now=now, audit=sink)
            assert result.ok is True
            assert result.error_code is None
            assert result.audit_reason == "ok"
            assert result.device is not None and result.device.id == env.device_id
            assert result.device_key is not None
            assert result.device_key.key_id == env.key_id
            assert result.session is not None and result.session.id == env.session_id
        assert [record.outcome for record in audits] == ["ok", "ok", "ok"]

    asyncio.run(exercise())


def test_rejects_malformed_and_header_failures() -> None:
    async def exercise() -> None:
        env = await _seed()
        other_key = ec.generate_private_key(ec.SECP256R1())
        claims = _claims(env)
        valid = _token(env, claims)
        header_b64, payload_b64, signature_b64 = valid.split(".")

        cases: list[tuple[str | None, str, str | None]] = [
            (None, "missing_proof", "device_proof_required"),
            ("", "missing_proof", "device_proof_required"),
            ("   ", "missing_proof", "device_proof_required"),
            ("abc", "malformed_jws", None),
            ("a.b", "malformed_jws", None),
            ("a.b.c.d", "malformed_jws", None),
            ("!!.??.$$", "malformed_jws", None),
            (
                f"{_b64url(b'[]')}.{payload_b64}.{signature_b64}",
                "malformed_header",
                None,
            ),
            (
                f"{_b64url(b'not-json')}.{payload_b64}.{signature_b64}",
                "malformed_header",
                None,
            ),
            (
                f"{header_b64}.{_b64url(b'[]')}.{signature_b64}",
                "malformed_payload",
                None,
            ),
            (
                _token(env, claims, typ="JWT"),
                "invalid_typ",
                None,
            ),
            (
                _token(env, claims, alg="none"),
                "unsupported_alg",
                None,
            ),
            (
                _token(env, claims, alg="HS256"),
                "unsupported_alg",
                None,
            ),
            (
                _token(env, claims, alg="RS256"),
                "unsupported_alg",
                None,
            ),
            (
                _token(env, claims, kid=""),
                "missing_kid",
                None,
            ),
            (
                _token(env, claims, kid="unknown-key"),
                "unknown_key",
                None,
            ),
            (
                _token(env, claims, key=other_key),
                "signature_invalid",
                None,
            ),
        ]
        for proof, reason, error_code in cases:
            result = await _verify(env, proof)
            assert result.ok is False, reason
            assert result.audit_reason == reason, reason
            if error_code is not None:
                assert result.error_code == error_code, reason
            else:
                assert result.error_code == "device_proof_invalid", reason

        # Tampering with the payload after signing must fail the signature.
        tampered_claims = _claims(env)
        tampered_payload = _b64url(
            json.dumps(tampered_claims, separators=(",", ":")).encode("utf-8")
        )
        tampered = f"{header_b64}.{tampered_payload}.{signature_b64}"
        result = await _verify(env, tampered)
        assert result.ok is False
        assert result.audit_reason == "signature_invalid"

    asyncio.run(exercise())


def test_rejects_claim_mismatches_and_invalid_iat_jti() -> None:
    async def exercise() -> None:
        env = await _seed()
        claims_without_jti = _claims(env)
        del claims_without_jti["jti"]
        claims_without_sid = _claims(env)
        del claims_without_sid["sid"]

        cases: list[tuple[dict[str, Any], str]] = [
            (_claims(env, aud="https://evil.example.test"), "aud_mismatch"),
            (_claims(env, htm="GET"), "htm_mismatch"),
            (_claims(env, htm="post"), "htm_mismatch"),
            (_claims(env, htu=f"{HTU}/other"), "htu_mismatch"),
            (_claims(env, htu=f"{HTU}#fragment"), "htu_mismatch"),
            (
                _claims(env, iat=int(T0.timestamp()) - 61),
                "iat_out_of_window",
            ),
            (
                _claims(env, iat=int(T0.timestamp()) + 61),
                "iat_out_of_window",
            ),
            (_claims(env, iat=str(int(T0.timestamp()))), "iat_invalid"),
            (_claims(env, iat=True), "iat_invalid"),
            (claims_without_jti, "jti_missing"),
            (_claims(env, jti=""), "jti_missing"),
            (_claims(env, jti="short"), "jti_insufficient_entropy"),
            (_claims(env, jti="a" * 24), "jti_insufficient_entropy"),
            (_claims(env, did=str(uuid4())), "device_mismatch"),
            (_claims(env, did="not-a-uuid"), "device_mismatch"),
            (_claims(env, sid=str(uuid4())), "session_mismatch"),
            (_claims(env, sid="not-a-uuid"), "session_mismatch"),
            (claims_without_sid, "session_mismatch"),
        ]
        for claims, reason in cases:
            result = await _verify(env, _token(env, claims))
            assert result.ok is False, reason
            assert result.audit_reason == reason, reason
            assert result.error_code == "device_proof_invalid", reason

    asyncio.run(exercise())


def test_rejects_overflowing_iat_without_raising() -> None:
    async def exercise() -> None:
        env = await _seed()
        claims = _claims(env, iat=10**400)
        result = await _verify(env, _token(env, claims))
        assert result.ok is False
        assert result.error_code == "device_proof_invalid"
        assert result.audit_reason == "iat_out_of_range"

    asyncio.run(exercise())


def test_sessionless_verification_requires_explicit_opt_in() -> None:
    async def exercise() -> None:
        env = await _seed()
        proof = _token(env, _claims(env))
        with pytest.raises(
            ValueError,
            match="expected_session_id is required unless allow_sessionless=True",
        ):
            await _verify(env, proof, expected_session_id=None)

        # Explicit opt-in allows verification without session binding.
        result = await _verify(
            env,
            proof,
            expected_session_id=None,
            allow_sessionless=True,
        )
        assert result.ok is True
        assert result.audit_reason == "ok"

    asyncio.run(exercise())


def test_replayed_jti_is_rejected() -> None:
    async def exercise() -> None:
        env = await _seed()
        replay_store = MemoryJtiReplayStore()
        proof = _token(env, _claims(env))
        first = await _verify(env, proof, replay_store=replay_store)
        assert first.ok is True
        second = await _verify(env, proof, replay_store=replay_store)
        assert second.ok is False
        assert second.error_code == "device_proof_invalid"
        assert second.audit_reason == "jti_replayed"

        # A different jti with the same request binding is accepted.
        third = await _verify(env, _token(env, _claims(env)), replay_store=replay_store)
        assert third.ok is True

    asyncio.run(exercise())


def test_rejects_revoked_and_expired_devices_keys_and_sessions() -> None:
    async def exercise() -> None:
        # Pending device is rejected by default and allowed for registration.
        pending = await _seed(trust_state="pending")
        denied = await _verify(pending, _token(pending, _claims(pending)))
        assert denied.ok is False
        assert denied.error_code == "device_proof_invalid"
        assert denied.audit_reason == "device_not_trusted"
        allowed = await _verify(
            pending,
            _token(pending, _claims(pending)),
            allow_pending_device=True,
        )
        assert allowed.ok is True

        # Trust expiry is reported as device_trust_expired.
        expired_trust = await _seed(trust_expires_at=_at(1))
        result = await _verify(
            expired_trust,
            _token(expired_trust, _claims(expired_trust, now=_at(1))),
            now=_at(1),
        )
        assert result.ok is False
        assert result.error_code == "device_trust_expired"
        assert result.audit_reason == "device_trust_expired"

        # Revoked device.
        revoked_device = await _seed()
        async with revoked_device.devices.transaction() as ops:
            assert await ops.mark_device_revoked(
                revoked_device.device_id, reason="test", now=T0
            )
        result = await _verify(
            revoked_device, _token(revoked_device, _claims(revoked_device))
        )
        assert result.ok is False
        assert result.error_code == "device_revoked"
        assert result.audit_reason == "device_revoked"

        # Revoked key.
        revoked_key = await _seed()
        async with revoked_key.devices.transaction() as ops:
            assert await ops.revoke_device_key(
                revoked_key.key_pk, reason="test", now=T0
            )
        result = await _verify(revoked_key, _token(revoked_key, _claims(revoked_key)))
        assert result.ok is False
        assert result.audit_reason == "key_revoked"

        # Expired key.
        expired_key = await _seed(key_expires_at=T0)
        result = await _verify(expired_key, _token(expired_key, _claims(expired_key)))
        assert result.ok is False
        assert result.audit_reason == "key_expired"

        # Retired key during grace is allowed for requests, rejected for
        # rotation/reissue flows that pass allow_grace_key=False.
        rotated = await _seed()
        async with rotated.devices.transaction() as ops:
            assert await ops.rotate_device_key(
                old_key_pk=rotated.key_pk,
                new_key=NewDeviceKey(
                    id=uuid4(),
                    device_id=rotated.device_id,
                    key_id="device-key-2",
                    public_key_jwk=rotated.jwk,
                    created_at=T0,
                ),
                now=T0,
                grace_expires_at=_at(60),
            )
        grace_ok = await _verify(rotated, _token(rotated, _claims(rotated)))
        assert grace_ok.ok is True
        retired_denied = await _verify(
            rotated,
            _token(rotated, _claims(rotated)),
            allow_grace_key=False,
        )
        assert retired_denied.ok is False
        assert retired_denied.audit_reason == "key_retired"

        # Revoked session.
        revoked_session = await _seed()
        async with revoked_session.sessions.transaction() as ops:
            assert await ops.revoke_session(
                revoked_session.session_id, reason="test", now=T0
            )
        result = await _verify(
            revoked_session, _token(revoked_session, _claims(revoked_session))
        )
        assert result.ok is False
        assert result.audit_reason == "session_revoked"

        # Expired session.
        expired_session = await _seed(session_expires_at=T0)
        result = await _verify(
            expired_session, _token(expired_session, _claims(expired_session))
        )
        assert result.ok is False
        assert result.audit_reason == "session_expired"

        # Session bound to a different device.
        mismatch = await _seed(session_device_id=uuid4())
        result = await _verify(mismatch, _token(mismatch, _claims(mismatch)))
        assert result.ok is False
        assert result.audit_reason == "session_device_mismatch"

        # Missing session row.
        missing = await _seed()
        missing_session_id = uuid4()
        result = await _verify(
            missing,
            _token(missing, _claims(missing, sid=str(missing_session_id))),
            expected_session_id=missing_session_id,
        )
        assert result.ok is False
        assert result.audit_reason == "session_missing"

    asyncio.run(exercise())


class _ChallengeStore:
    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}

    def add(
        self,
        challenge: str,
        *,
        purpose: str,
        device_id: UUID,
        session_id: UUID | None,
        expires_at: datetime,
    ) -> None:
        self.records[hash_challenge(challenge)] = {
            "purpose": purpose,
            "device_id": device_id,
            "session_id": session_id,
            "expires_at": expires_at,
            "consumed": False,
        }

    async def consume(self, context: DeviceProofChallengeContext) -> bool:
        record = self.records.get(context.challenge_hash)
        if record is None or record["consumed"]:
            return False
        if context.now >= record["expires_at"]:
            return False
        if context.purpose != record["purpose"]:
            return False
        if context.device_id != record["device_id"]:
            return False
        if context.session_id != record["session_id"]:
            return False
        record["consumed"] = True
        return True


def test_challenge_binding_requires_match_and_single_use() -> None:
    async def exercise() -> None:
        env = await _seed()
        store = _ChallengeStore()
        challenge = secrets.token_urlsafe(32)
        store.add(
            challenge,
            purpose="device_key_rotate",
            device_id=env.device_id,
            session_id=env.session_id,
            expires_at=_at(120),
        )

        # Missing ch when a challenge is required.
        result = await _verify(
            env,
            _token(env, _claims(env)),
            challenge_purpose="device_key_rotate",
            consume_challenge=store.consume,
        )
        assert result.ok is False
        assert result.audit_reason == "challenge_missing"

        # Expected hash mismatch.
        result = await _verify(
            env,
            _token(env, _claims(env, ch="wrong-challenge")),
            expected_challenge_hash=hash_challenge(challenge),
        )
        assert result.ok is False
        assert result.audit_reason == "challenge_mismatch"

        # Valid challenge proof succeeds once.
        replay_store = MemoryJtiReplayStore()
        claims = _claims(env, ch=challenge)
        result = await _verify(
            env,
            _token(env, claims),
            replay_store=replay_store,
            challenge_purpose="device_key_rotate",
            expected_challenge_hash=hash_challenge(challenge),
            consume_challenge=store.consume,
        )
        assert result.ok is True

        # Reusing the same challenge with a fresh jti is rejected.
        result = await _verify(
            env,
            _token(env, _claims(env, ch=challenge)),
            replay_store=replay_store,
            challenge_purpose="device_key_rotate",
            consume_challenge=store.consume,
        )
        assert result.ok is False
        assert result.audit_reason == "challenge_rejected"

        # Wrong purpose is rejected.
        purpose_store = _ChallengeStore()
        purpose_store.add(
            challenge,
            purpose="device_key_rotate",
            device_id=env.device_id,
            session_id=env.session_id,
            expires_at=_at(120),
        )
        result = await _verify(
            env,
            _token(env, _claims(env, ch=challenge)),
            challenge_purpose="device_proof",
            consume_challenge=purpose_store.consume,
        )
        assert result.ok is False
        assert result.audit_reason == "challenge_rejected"

        # Expired challenge is rejected.
        expired_store = _ChallengeStore()
        expired_store.add(
            challenge,
            purpose="device_key_rotate",
            device_id=env.device_id,
            session_id=env.session_id,
            expires_at=T0,
        )
        result = await _verify(
            env,
            _token(env, _claims(env, ch=challenge)),
            challenge_purpose="device_key_rotate",
            consume_challenge=expired_store.consume,
        )
        assert result.ok is False
        assert result.audit_reason == "challenge_rejected"

        # Wrong device binding is rejected.
        binding_store = _ChallengeStore()
        binding_store.add(
            challenge,
            purpose="device_key_rotate",
            device_id=uuid4(),
            session_id=env.session_id,
            expires_at=_at(120),
        )
        result = await _verify(
            env,
            _token(env, _claims(env, ch=challenge)),
            challenge_purpose="device_key_rotate",
            consume_challenge=binding_store.consume,
        )
        assert result.ok is False
        assert result.audit_reason == "challenge_rejected"

        # Challenge store outage is fail-closed.
        async def unavailable(_: DeviceProofChallengeContext) -> bool:
            raise AuthUnavailable

        result = await _verify(
            env,
            _token(env, _claims(env, ch=challenge)),
            challenge_purpose="device_key_rotate",
            consume_challenge=unavailable,
        )
        assert result.ok is False
        assert result.error_code == "auth_unavailable"
        assert result.audit_reason == "store_unavailable"

    asyncio.run(exercise())


def test_fail_closed_when_jti_replay_store_is_unavailable() -> None:
    async def exercise() -> None:
        env = await _seed()
        replay_store = MemoryJtiReplayStore()
        replay_store.available = False
        audits: list[DeviceProofAuditRecord] = []

        async def sink(record: DeviceProofAuditRecord) -> None:
            audits.append(record)

        result = await _verify(
            env,
            _token(env, _claims(env)),
            replay_store=replay_store,
            audit=sink,
        )
        assert result.ok is False
        assert result.error_code == "auth_unavailable"
        assert result.audit_reason == "store_unavailable"
        assert audits[-1].outcome == "denied"
        assert audits[-1].error_code == "auth_unavailable"

        class _FailingStore:
            async def record_jti(self, **_: Any) -> bool:
                raise AuthUnavailable

            async def prune_expired_jti(self, *, now: datetime) -> int:
                raise AuthUnavailable

        result = await _verify(
            env,
            _token(env, _claims(env)),
            replay_store=_FailingStore(),
        )
        assert result.ok is False
        assert result.error_code == "auth_unavailable"
        assert result.audit_reason == "store_unavailable"

    asyncio.run(exercise())


def test_rate_limiter_and_audit_never_expose_proof_secrets() -> None:
    async def exercise() -> None:
        env = await _seed()
        audits: list[DeviceProofAuditRecord] = []
        limited: list[DeviceProofRateLimitContext] = []
        private_value = env.private_key.private_numbers().private_value
        private_bytes = private_value.to_bytes(32, "big")

        async def sink(record: DeviceProofAuditRecord) -> None:
            audits.append(record)

        async def limiter(context: DeviceProofRateLimitContext) -> bool:
            limited.append(context)
            return True

        jti = secrets.token_urlsafe(24)
        challenge = secrets.token_urlsafe(32)
        proof = _token(env, _claims(env, aud="https://evil.example.test", jti=jti))
        result = await _verify(
            env,
            proof,
            audit=sink,
            rate_limiter=limiter,
            expected_challenge_hash=hash_challenge(challenge),
        )
        assert result.ok is False
        assert result.audit_reason == "aud_mismatch"
        assert len(limited) == 1
        assert limited[0].device_id == env.device_id
        assert limited[0].key_id == env.key_id
        assert limited[0].reason == "aud_mismatch"

        # Successful audit record.
        ok = await _verify(
            env,
            _token(env, _claims(env)),
            audit=sink,
            rate_limiter=limiter,
        )
        assert ok.ok is True
        assert len(audits) == 2

        for record in audits:
            serialized = json.dumps(
                dataclasses.asdict(record), default=str, sort_keys=True
            )
            assert jti not in serialized
            assert hash_jti(jti) not in serialized
            assert challenge not in serialized
            assert hash_challenge(challenge) not in serialized
            assert private_bytes.hex() not in serialized
            assert "jti" not in serialized
            assert "private_key" not in serialized

        # Rate limiter denial changes only the audit reason, not acceptance.
        async def deny_limiter(_: DeviceProofRateLimitContext) -> bool:
            return False

        denied = await _verify(
            env,
            _token(env, _claims(env, aud="https://evil.example.test")),
            audit=sink,
            rate_limiter=deny_limiter,
        )
        assert denied.ok is False
        assert denied.audit_reason == "rate_limited"

        # Rate limiter outage is also fail-closed.
        async def broken_limiter(_: DeviceProofRateLimitContext) -> bool:
            raise AuthUnavailable

        broken = await _verify(
            env,
            _token(env, _claims(env, aud="https://evil.example.test")),
            audit=sink,
            rate_limiter=broken_limiter,
        )
        assert broken.ok is False
        assert broken.audit_reason == "rate_limited"

    asyncio.run(exercise())


def test_postgres_jti_store_unique_insert_concurrency_retention_and_prune(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            devices = PostgresDeviceRevocationStore(sessions)
            owner_id = uuid4()
            device_id = uuid4()
            async with devices.transaction() as ops:
                assert await ops.create_owner(owner_id, now=T0)
                await ops.insert_device(
                    NewDevice(
                        id=device_id,
                        owner_id=owner_id,
                        name="Phone",
                        client_type="browser",
                        created_at=T0,
                        trust_state="trusted",
                        trust_established_at=T0,
                        capabilities={},
                    )
                )
            store = PostgresJtiReplayStore(sessions)
            jti_hash = hash_jti(secrets.token_urlsafe(24))
            assert (
                await store.record_jti(
                    jti_hash=jti_hash,
                    device_id=device_id,
                    now=T0,
                    retention_seconds=300,
                )
                is True
            )
            assert (
                await store.record_jti(
                    jti_hash=jti_hash,
                    device_id=device_id,
                    now=T0,
                    retention_seconds=300,
                )
                is False
            )
            async with sessions() as session:
                row = (
                    (
                        await session.execute(
                            select(auth_proof_jti).where(
                                auth_proof_jti.c.jti_hash == jti_hash
                            )
                        )
                    )
                    .mappings()
                    .one()
                )
                assert row["device_id"] == device_id
                assert row["occurred_at"] == T0
                assert row["expires_at"] == T0 + timedelta(seconds=300)

            # Concurrent replays of the same jti yield exactly one winner.
            concurrent_hash = hash_jti(secrets.token_urlsafe(24))
            results = await asyncio.gather(
                *[
                    store.record_jti(
                        jti_hash=concurrent_hash,
                        device_id=device_id,
                        now=T0,
                    )
                    for _ in range(4)
                ]
            )
            assert results.count(True) == 1
            assert results.count(False) == 3

            # 5-minute retention: rows survive until expires_at then prune.
            assert await store.prune_expired_jti(now=_at(299)) == 0
            assert await store.prune_expired_jti(now=_at(300)) == 2
            assert await store.prune_expired_jti(now=_at(300)) == 0

            # Invalid hash or retention is a programming error.
            with pytest.raises(ValueError):
                await store.record_jti(
                    jti_hash="not-a-sha256",
                    device_id=device_id,
                    now=T0,
                )
            with pytest.raises(ValueError):
                await store.record_jti(
                    jti_hash=hash_jti("x"),
                    device_id=device_id,
                    now=T0,
                    retention_seconds=0,
                )

            # Database errors map to AuthUnavailable (fail closed).
            class _BrokenSession:
                async def scalar(self, *args: Any, **kwargs: Any) -> Any:
                    raise SQLAlchemyError("database down")

                async def execute(self, *args: Any, **kwargs: Any) -> Any:
                    raise SQLAlchemyError("database down")

            ops = PostgresJtiReplayOps(cast(Any, _BrokenSession()))
            with pytest.raises(AuthUnavailable):
                await ops.record_jti(
                    jti_hash=hash_jti("x"),
                    device_id=device_id,
                    now=T0,
                )
            with pytest.raises(AuthUnavailable):
                await ops.prune_expired_jti(now=T0)
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def _upgrade_to(sync_connection, revision: str) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    command.upgrade(cfg, revision)


def _downgrade_to(sync_connection, revision: str) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    command.downgrade(cfg, revision)


def test_auth_proof_jti_migration_up_down_round_trip(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, PREVIOUS_REVISION)
                )
                await connection.commit()
            async with engine.connect() as connection:
                assert not await connection.run_sync(
                    lambda sync: inspect(sync).has_table("auth_proof_jti")
                )

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "9f3b7c2e5a81")
                )
                await connection.commit()
            async with engine.connect() as connection:
                columns = {
                    row[0]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'auth_proof_jti'"
                            )
                        )
                    ).all()
                }
                index = (
                    await connection.execute(
                        text(
                            "SELECT indexname FROM pg_indexes "
                            "WHERE schemaname = 'public' "
                            "AND tablename = 'auth_proof_jti' "
                            "AND indexname = 'auth_proof_jti_expires_at'"
                        )
                    )
                ).scalar_one_or_none()
                check = (
                    await connection.execute(
                        text(
                            "SELECT conname FROM pg_constraint "
                            "WHERE conrelid = 'auth_proof_jti'::regclass "
                            "AND conname = 'auth_proof_jti_expires_check'"
                        )
                    )
                ).scalar_one_or_none()
            assert columns == {"jti_hash", "device_id", "occurred_at", "expires_at"}
            assert index == "auth_proof_jti_expires_at"
            assert check == "auth_proof_jti_expires_check"

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, PREVIOUS_REVISION)
                )
                await connection.commit()
            async with engine.connect() as connection:
                assert not await connection.run_sync(
                    lambda sync: inspect(sync).has_table("auth_proof_jti")
                )

            async with engine.connect() as connection:
                await connection.run_sync(lambda sync: _upgrade_to(sync, "head"))
                await connection.commit()
            async with engine.connect() as connection:
                assert await connection.run_sync(
                    lambda sync: inspect(sync).has_table("auth_proof_jti")
                )
        finally:
            await engine.dispose()

    asyncio.run(exercise())
