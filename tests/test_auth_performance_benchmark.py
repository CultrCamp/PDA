"""Authentication performance benchmark (#488 / FR-12.109~110 / NFR-15 / V27).

Measures server-side ``AuthService.authorize`` latency against real
PostgreSQL (PGlite wire protocol) with an Owner and ten distinct Level 1
Device-bound sessions. It also verifies the V27 write/audit volume invariants:
no ``auth_audit`` rows for ordinary authenticated requests, no ``auth_state``
JSONB aggregate table, and throttled activity/proof timestamp writes.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import secrets
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import func, select, text
from starlette.exceptions import HTTPException
from starlette.requests import Request

from pda_api.auth import AuthService, AuthSettings, digest
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_devices import (
    NewDevice,
    NewDeviceKey,
    PostgresDeviceRevocationOps,
)
from pda_persistence.auth_proof import public_key_to_jwk, sign_device_proof
from pda_persistence.auth_sessions import (
    NewSession,
    NewSessionToken,
    PostgresSessionTokenOps,
)
from pda_persistence.auth_store import (
    NormalizedAuthTx,
    PostgresNormalizedAuthStore,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.schema import auth_audit, auth_proof_jti

ORIGIN = "https://testserver"
METHOD = "PUT"
PATH = "/api/v1/settings/expression"
HTU = f"{ORIGIN}{PATH}"
SESSION_COUNT = 10
SEQUENTIAL_REQUESTS = 100
CONCURRENT_REQUESTS = 100
ACTIVITY_WRITE_INTERVAL_SECONDS = 60

_CURRENT_SESSION: ContextVar[UUID | None] = ContextVar(
    "benchmark_current_session", default=None
)


@dataclass(frozen=True, slots=True)
class SessionFixture:
    device_id: UUID
    session_id: UUID
    key_id: str
    private_key: ec.EllipticCurvePrivateKey
    token: str
    csrf: str


@dataclass
class WriteLog:
    activity_calls: int = 0
    activity_writes: list[tuple[UUID, datetime]] = field(default_factory=list)
    proof_calls: int = 0
    proof_writes: list[tuple[UUID, datetime]] = field(default_factory=list)
    device_proof_calls: int = 0
    device_proof_writes: list[tuple[UUID, datetime]] = field(default_factory=list)
    key_use_calls: int = 0
    key_use_writes: list[tuple[UUID, datetime]] = field(default_factory=list)
    lock_wait_samples_ms: list[float] = field(default_factory=list)


class CountingStore:
    """Count overlapping auth transactions without changing store semantics."""

    def __init__(self, inner: PostgresNormalizedAuthStore) -> None:
        self._inner = inner
        self.active_transactions = 0
        self.max_active_transactions = 0
        self._active_sessions: dict[UUID, int] = {}
        self.max_active_sessions = 0

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[NormalizedAuthTx]:
        self.active_transactions += 1
        self.max_active_transactions = max(
            self.max_active_transactions, self.active_transactions
        )
        session_id = _CURRENT_SESSION.get()
        if session_id is not None:
            self._active_sessions[session_id] = (
                self._active_sessions.get(session_id, 0) + 1
            )
            self.max_active_sessions = max(
                self.max_active_sessions, len(self._active_sessions)
            )
        try:
            async with self._inner.transaction() as tx:
                yield tx
        finally:
            self.active_transactions -= 1
            if session_id is not None:
                remaining = self._active_sessions[session_id] - 1
                if remaining <= 0:
                    del self._active_sessions[session_id]
                else:
                    self._active_sessions[session_id] = remaining


def _percentile(values: list[float], percentile: float) -> float:
    """Return a linearly interpolated percentile for a non-empty sample."""
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile / 100.0
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _summary(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {"count": 0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0}
    return {
        "count": len(values),
        "p50_ms": round(_percentile(values, 50), 3),
        "p95_ms": round(_percentile(values, 95), 3),
        "p99_ms": round(_percentile(values, 99), 3),
        "max_ms": round(max(values), 3),
    }


def _request(session: SessionFixture, proof: str) -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": METHOD,
        "scheme": "https",
        "path": PATH,
        "raw_path": PATH.encode(),
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"origin", ORIGIN.encode()),
            (b"cookie", f"__Host-pda-session={session.token}".encode()),
            (b"x-csrf-token", session.csrf.encode()),
            (b"x-pda-device-proof", proof.encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 443),
        "root_path": "",
    }
    return Request(scope)


def _proof(session: SessionFixture) -> str:
    claims: dict[str, object] = {
        "aud": ORIGIN,
        "htm": METHOD,
        "htu": HTU,
        "iat": int(time.time()),
        "jti": secrets.token_urlsafe(24),
        "did": str(session.device_id),
        "sid": str(session.session_id),
    }
    return sign_device_proof(session.private_key, kid=session.key_id, claims=claims)


async def _authorize_once(
    service: AuthService,
    session: SessionFixture,
    expected_owner_id: UUID,
) -> float:
    # Client-side proof signing and request construction are outside the
    # measured server-side authorization latency.
    proof = _proof(session)
    request = _request(session, proof)
    started = time.perf_counter()
    owner_id = await service.authorize(request)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    assert owner_id == expected_owner_id
    return elapsed_ms


async def _seed(
    store: PostgresNormalizedAuthStore, now: datetime
) -> tuple[UUID, list[SessionFixture]]:
    owner_id = uuid4()
    fixtures: list[SessionFixture] = []
    stale = now - timedelta(seconds=120)
    async with store.transaction() as tx:
        assert await tx.devices.create_owner(owner_id, now=now)
        for index in range(SESSION_COUNT):
            device_id = uuid4()
            key_pk = uuid4()
            key_id = f"benchmark-key-{index}-{uuid4().hex[:8]}"
            session_id = uuid4()
            private_key = ec.generate_private_key(ec.SECP256R1())
            token = secrets.token_urlsafe(32)
            csrf = secrets.token_urlsafe(32)
            await tx.devices.insert_device(
                NewDevice(
                    id=device_id,
                    owner_id=owner_id,
                    name=f"Benchmark Device {index}",
                    client_type="browser",
                    created_at=now,
                    assurance_level=1,
                    trust_state="trusted",
                    trust_established_at=now,
                    trust_expires_at=now + timedelta(days=30),
                    capabilities={},
                )
            )
            assert await tx.devices.insert_device_key(
                NewDeviceKey(
                    id=key_pk,
                    device_id=device_id,
                    key_id=key_id,
                    public_key_jwk=public_key_to_jwk(private_key.public_key()),
                    created_at=now,
                    algorithm="ES256",
                    protection="software_non_extractable",
                )
            )
            await tx.sessions.create_session(
                session=NewSession(
                    id=session_id,
                    owner_id=owner_id,
                    auth_method="passkey",
                    issued_at=now,
                    last_activity_at=stale,
                    absolute_expires_at=now + timedelta(days=1),
                    device_id=device_id,
                    binding_level=1,
                    last_proof_at=stale,
                    last_verified_at=now,
                ),
                token=NewSessionToken(
                    id=uuid4(),
                    token_hash=digest(token),
                    csrf_hash=digest(csrf),
                    issued_at=now,
                ),
            )
            fixtures.append(
                SessionFixture(
                    device_id=device_id,
                    session_id=session_id,
                    key_id=key_id,
                    private_key=private_key,
                    token=token,
                    csrf=csrf,
                )
            )
    return owner_id, fixtures


def _install_write_counters(
    monkeypatch: pytest.MonkeyPatch, log: WriteLog
) -> None:
    original_activity = PostgresSessionTokenOps.record_activity

    async def counting_activity(
        self: PostgresSessionTokenOps,
        session_id: UUID,
        *,
        now: datetime,
        min_interval_seconds: int,
    ) -> bool:
        log.activity_calls += 1
        result = await original_activity(
            self,
            session_id,
            now=now,
            min_interval_seconds=min_interval_seconds,
        )
        if result:
            log.activity_writes.append((session_id, now))
        return result

    monkeypatch.setattr(
        PostgresSessionTokenOps, "record_activity", counting_activity
    )

    original_proof = PostgresSessionTokenOps.record_proof

    async def counting_proof(
        self: PostgresSessionTokenOps,
        session_id: UUID,
        *,
        now: datetime,
        min_interval_seconds: int,
    ) -> bool:
        log.proof_calls += 1
        result = await original_proof(
            self,
            session_id,
            now=now,
            min_interval_seconds=min_interval_seconds,
        )
        if result:
            log.proof_writes.append((session_id, now))
        return result

    monkeypatch.setattr(PostgresSessionTokenOps, "record_proof", counting_proof)

    original_device_proof = PostgresDeviceRevocationOps.record_device_proof

    async def counting_device_proof(
        self: PostgresDeviceRevocationOps,
        device_id: UUID,
        *,
        now: datetime,
        min_interval_seconds: int,
    ) -> bool:
        log.device_proof_calls += 1
        result = await original_device_proof(
            self,
            device_id,
            now=now,
            min_interval_seconds=min_interval_seconds,
        )
        if result:
            log.device_proof_writes.append((device_id, now))
        return result

    monkeypatch.setattr(
        PostgresDeviceRevocationOps,
        "record_device_proof",
        counting_device_proof,
    )

    original_key_use = PostgresDeviceRevocationOps.record_device_key_use

    async def counting_key_use(
        self: PostgresDeviceRevocationOps,
        key_pk: UUID,
        *,
        now: datetime,
        min_interval_seconds: int,
    ) -> bool:
        log.key_use_calls += 1
        result = await original_key_use(
            self,
            key_pk,
            now=now,
            min_interval_seconds=min_interval_seconds,
        )
        if result:
            log.key_use_writes.append((key_pk, now))
        return result

    monkeypatch.setattr(
        PostgresDeviceRevocationOps,
        "record_device_key_use",
        counting_key_use,
    )

    original_lock_session = PostgresSessionTokenOps.lock_session

    async def timed_lock_session(
        self: PostgresSessionTokenOps, session_id: UUID
    ) -> Any:
        started = time.perf_counter()
        try:
            return await original_lock_session(self, session_id)
        finally:
            log.lock_wait_samples_ms.append((time.perf_counter() - started) * 1000.0)

    monkeypatch.setattr(
        PostgresSessionTokenOps, "lock_session", timed_lock_session
    )


async def _count_rows(
    factory: Any, table: Any
) -> int:
    async with factory() as session:
        return int(
            (await session.execute(select(func.count()).select_from(table))).scalar_one()
        )


async def _auth_state_exists(factory: Any) -> bool:
    async with factory() as session:
        count = int(
            (
                await session.execute(
                    text(
                        "SELECT count(*) FROM information_schema.tables "
                        "WHERE table_schema = current_schema() "
                        "AND table_name = 'auth_state'"
                    )
                )
            ).scalar_one()
        )
    return count != 0


def _assert_throttled(
    writes: list[tuple[UUID, datetime]],
    *,
    request_count: int,
    elapsed: timedelta,
) -> None:
    allowed_rounds = 1 + int(
        elapsed.total_seconds() // ACTIVITY_WRITE_INTERVAL_SECONDS
    )
    assert len(writes) <= SESSION_COUNT * allowed_rounds
    assert len(writes) < request_count
    by_entity: dict[UUID, list[datetime]] = {}
    for entity_id, timestamp in writes:
        by_entity.setdefault(entity_id, []).append(timestamp)
    for timestamps in by_entity.values():
        ordered = sorted(timestamps)
        assert len(ordered) <= allowed_rounds
        for earlier, later in itertools.pairwise(ordered):
            assert later - earlier >= timedelta(
                seconds=ACTIVITY_WRITE_INTERVAL_SECONDS
            ) - timedelta(milliseconds=1)


async def _exercise(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await apply_migrations(dsn)
    engine = create_engine(
        dsn,
        pool_size=20,
        pool_timeout=30.0,
        command_timeout=30.0,
    )
    sessions_factory = create_sessionmaker(engine)
    try:
        store = PostgresNormalizedAuthStore(sessions_factory)
        counting_store = CountingStore(store)
        settings = AuthSettings(
            origin=ORIGIN,
            attempt_limit=1000,
            activity_write_interval_seconds=ACTIVITY_WRITE_INTERVAL_SECONDS,
        )
        service = AuthService(settings, counting_store)
        now = datetime.now(UTC)
        owner_id, fixtures = await _seed(store, now)

        log = WriteLog()
        _install_write_counters(monkeypatch, log)

        audit_before = await _count_rows(sessions_factory, auth_audit)
        jti_before = await _count_rows(sessions_factory, auth_proof_jti)
        auth_state_exists = await _auth_state_exists(sessions_factory)
        assert auth_state_exists is False

        started_at = time.perf_counter()

        sequential_latencies: list[float] = []
        sequential_errors: list[str] = []
        for index in range(SEQUENTIAL_REQUESTS):
            session = fixtures[index % SESSION_COUNT]
            try:
                sequential_latencies.append(
                    await _authorize_once(service, session, owner_id)
                )
            except (HTTPException, AuthUnavailable) as exc:
                sequential_errors.append(f"{type(exc).__name__}: {exc}")

        async def timed_concurrent(
            session: SessionFixture,
        ) -> tuple[float | None, str | None]:
            token = _CURRENT_SESSION.set(session.session_id)
            try:
                return await _authorize_once(service, session, owner_id), None
            except (HTTPException, AuthUnavailable) as exc:
                return None, f"{type(exc).__name__}: {exc}"
            finally:
                _CURRENT_SESSION.reset(token)

        concurrent_results = await asyncio.gather(
            *[
                timed_concurrent(fixtures[index % SESSION_COUNT])
                for index in range(CONCURRENT_REQUESTS)
            ]
        )
        concurrent_latencies = [
            latency for latency, _error in concurrent_results if latency is not None
        ]
        concurrent_errors = [
            error for _latency, error in concurrent_results if error is not None
        ]

        elapsed = timedelta(seconds=time.perf_counter() - started_at)

        audit_after = await _count_rows(sessions_factory, auth_audit)
        jti_after = await _count_rows(sessions_factory, auth_proof_jti)

        assert sequential_errors == []
        assert concurrent_errors == []
        assert len(sequential_latencies) == SEQUENTIAL_REQUESTS
        assert len(concurrent_latencies) == CONCURRENT_REQUESTS

        audit_delta = audit_after - audit_before
        jti_delta = jti_after - jti_before
        assert audit_delta == 0
        assert jti_delta == SEQUENTIAL_REQUESTS + CONCURRENT_REQUESTS

        total_requests = SEQUENTIAL_REQUESTS + CONCURRENT_REQUESTS
        _assert_throttled(
            log.activity_writes,
            request_count=total_requests,
            elapsed=elapsed,
        )
        _assert_throttled(
            log.proof_writes,
            request_count=total_requests,
            elapsed=elapsed,
        )
        _assert_throttled(
            log.device_proof_writes,
            request_count=total_requests,
            elapsed=elapsed,
        )
        _assert_throttled(
            log.key_use_writes,
            request_count=total_requests,
            elapsed=elapsed,
        )
        assert counting_store.max_active_transactions >= 2
        assert counting_store.max_active_sessions >= 2

        sequential = _summary(sequential_latencies)
        concurrent = _summary(concurrent_latencies)
        max_lock_wait_ms = round(max(log.lock_wait_samples_ms, default=0.0), 3)
        nfr15 = {
            "sequential_p95_le_50ms": sequential["p95_ms"] <= 50.0,
            "sequential_p99_le_100ms": sequential["p99_ms"] <= 100.0,
            "concurrent_p95_le_50ms": concurrent["p95_ms"] <= 50.0,
            "concurrent_p99_le_100ms": concurrent["p99_ms"] <= 100.0,
            "max_lock_wait_lt_100ms": max_lock_wait_ms < 100.0,
        }
        nfr15["all_pass"] = all(nfr15.values())
        report = {
            "environment": (
                "PGlite WASM PostgreSQL wire protocol (single-process in-memory); "
                "standalone PostgreSQL homelab hardware benchmark remains a "
                "deployment-environment check"
            ),
            "sessions": SESSION_COUNT,
            "elapsed_seconds": round(elapsed.total_seconds(), 3),
            "sequential": sequential,
            "concurrent": concurrent,
            "concurrency": {
                "max_active_transactions": counting_store.max_active_transactions,
                "max_active_sessions": counting_store.max_active_sessions,
            },
            "lock_wait": {
                "definition": (
                    "maximum session-row FOR UPDATE lock acquisition duration "
                    "during sequential and concurrent load (upper bound; includes "
                    "PGlite query queueing)"
                ),
                "samples": len(log.lock_wait_samples_ms),
                "max_ms": max_lock_wait_ms,
            },
            "write_volume": {
                "auth_audit_rows_before": audit_before,
                "auth_audit_rows_after": audit_after,
                "auth_audit_delta": audit_delta,
                "auth_state_table_exists": auth_state_exists,
                "auth_proof_jti_rows_before": jti_before,
                "auth_proof_jti_rows_after": jti_after,
                "auth_proof_jti_delta": jti_delta,
                "record_activity": {
                    "calls": log.activity_calls,
                    "writes": len(log.activity_writes),
                },
                "record_proof": {
                    "calls": log.proof_calls,
                    "writes": len(log.proof_writes),
                },
                "record_device_proof": {
                    "calls": log.device_proof_calls,
                    "writes": len(log.device_proof_writes),
                },
                "record_device_key_use": {
                    "calls": log.key_use_calls,
                    "writes": len(log.key_use_writes),
                },
            },
            "nfr15": nfr15,
        }
        print("AUTH_BENCHMARK_RESULT " + json.dumps(report, sort_keys=True))
    finally:
        await engine.dispose()


def test_auth_performance_benchmark(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asyncio.run(_exercise(postgres_dsn, monkeypatch))
