"""Audit append-only integrity report tests (#41 AC3)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import insert

from pda_api.main import create_app
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.audit_read import (
    AuditIntegrityReport,
    AuditReadUnavailable,
    AuditTableIntegrity,
    PostgresAuditReader,
    verify_audit_integrity,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.schema import owner, provider_audit

ORIGIN = "http://testserver"


def _authorize(owner_id: UUID):
    async def authorize(_request: Request) -> UUID:
        return owner_id

    return authorize


class _FakeIntegrityReader:
    def __init__(self, report=None, *, fail: bool = False) -> None:
        self._report = report
        self._fail = fail

    async def audit_integrity(self):
        if self._fail:
            raise AuditReadUnavailable("audit tables are unavailable")
        return self._report


def test_verify_audit_integrity_reports_append_only_tables(
    postgres_dsn: str,
) -> None:
    async def run() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        try:
            sessions = create_sessionmaker(engine)
            owner_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(insert(owner).values(id=owner_id))
                await session.execute(
                    insert(provider_audit).values(
                        event_id=uuid4(),
                        owner_id=owner_id,
                        provider_id=None,
                        action="provider.created",
                        occurred_at=datetime.now(UTC),
                        record={"schema_version": 1, "outcome": "ok"},
                    )
                )
            report = await verify_audit_integrity(sessions)
            assert report.append_only is True
            assert [table.table for table in report.tables] == [
                "auth_audit",
                "provider_audit",
                "tool_audit",
                "notification_audit",
            ]
            assert all(table.append_only for table in report.tables)
            rows = {table.table: table.rows for table in report.tables}
            assert rows["provider_audit"] == 1
            assert all(value >= 0 for value in rows.values())
            payload = report.as_dict()
            assert payload["append_only"] is True
            assert payload["tables"][0]["can_update"] is False
            assert payload["tables"][0]["can_delete"] is False
            assert payload["tables"][0]["can_truncate"] is False
            reader = PostgresAuditReader(sessions, owner_id)
            assert (await reader.audit_integrity()).append_only is True
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_ops_audit_integrity_route_requires_auth_and_reports_status() -> None:
    with TestClient(create_app(), base_url=ORIGIN) as client:
        response = client.get("/api/v1/ops/audit/integrity")
        assert response.status_code == 401
        assert response.headers["Cache-Control"] == "no-store"

    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get("/api/v1/ops/audit/integrity")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {
            "append_only": None,
            "tables": [],
            "unavailable": True,
        }

    report = AuditIntegrityReport(
        tables=(
            AuditTableIntegrity(
                domain="auth",
                table="auth_audit",
                can_update=False,
                can_delete=False,
                can_truncate=False,
                rows=3,
            ),
        )
    )
    app.state.audit_reader = _FakeIntegrityReader(report)
    with TestClient(app, base_url=ORIGIN) as client:
        body = client.get("/api/v1/ops/audit/integrity").json()
    assert body["unavailable"] is False
    assert body["append_only"] is True
    assert body["tables"][0] == {
        "domain": "auth",
        "table": "auth_audit",
        "append_only": True,
        "can_update": False,
        "can_delete": False,
        "can_truncate": False,
        "rows": 3,
    }

    app.state.audit_reader = _FakeIntegrityReader(fail=True)
    with TestClient(app, base_url=ORIGIN) as client:
        failed = client.get("/api/v1/ops/audit/integrity")
    assert failed.status_code == 503
    assert failed.json()["code"] == "audit_unavailable"
