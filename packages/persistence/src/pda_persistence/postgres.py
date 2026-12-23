import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap

from pda_persistence.chat import (
    CHAT_EVENT,
    ActiveSnapshot,
    ChatCapacity,
    ChatConflict,
    ChatEvent,
    ChatMissing,
    ChatRole,
    ChatUnavailable,
    CleanupResult,
    Conversation,
    EventType,
    Message,
    Turn,
    TurnState,
    WorkerHealth,
    WorkerStatus,
)
from pda_persistence.retention import DEFAULT_RETENTION_DAYS
from pda_persistence.settings import ChatCipher


@dataclass(frozen=True, slots=True)
class Claim:
    turn: Turn
    request_id: UUID
    worker_id: UUID
    input_sequence: int
    core_version: int
    tone: str
    system_prompt: str = ""
    persona_id: UUID | None = None
    character_id: UUID | None = None
    personality_expression: str = ""
    owner_id: UUID | None = None
    ephemeral: bool = False
    temporary: bool = False
    recall_existing_memories: bool = False


def _personality_expression(row: asyncpg.Record) -> str:
    parts: list[str] = []
    tags = row["tone_tags"] or ()
    if tags:
        parts.append("speaking style tags: " + ", ".join(tags))
    tastes = row["tastes"] or ()
    if tastes:
        parts.append("tastes: " + ", ".join(tastes))
    habits = row["habits"] or ()
    if habits:
        parts.append("habits: " + ", ".join(habits))
    warmth = row["relationship_warmth"]
    playfulness = row["relationship_playfulness"]
    formality = row["relationship_formality"]
    if warmth is not None:
        parts.append(
            "relationship expression: "
            f"warmth={float(warmth):.2f}, playfulness={float(playfulness):.2f}, "
            f"formality={float(formality):.2f}"
        )
    return "; ".join(parts)


_CONVERSATION_SELECT = """SELECT c.id, c.persona_id, p.name AS persona_name, c.created_at,
       c.version, c.active, c.status, c.archived_at,
       COALESCE(MAX(m.created_at), c.created_at) AS last_activity,
       COUNT(m.id)::int AS message_count
FROM conversation c
JOIN persona p ON p.id = c.persona_id
LEFT JOIN message m ON m.conversation_id = c.id"""


class PostgresChat:
    def __init__(self, pool: asyncpg.Pool, cipher: ChatCipher) -> None:
        self._pool = pool
        self._cipher = cipher

    def personality_base(self, row: asyncpg.Record, persona_id: UUID) -> str:
        content = row["base_system_prompt_cipher"]
        if content is None:
            return ""
        return self._cipher.decrypt(
            content,
            row["base_system_prompt_key_version"],
            b"persona-system-prompt:" + persona_id.bytes,
        )

    async def write_personality_base(
        self,
        connection: asyncpg.Connection,
        persona_id: UUID,
        system_prompt: str,
        *,
        initial_only: bool = False,
    ) -> None:
        if not system_prompt and initial_only:
            return
        content, key_version = (
            self._cipher.encrypt(
                system_prompt, b"persona-system-prompt:" + persona_id.bytes
            )
            if system_prompt
            else (None, None)
        )
        await connection.execute(
            "UPDATE persona_traits SET base_system_prompt_cipher=$2, base_system_prompt_key_version=$3 WHERE persona_id=$1 AND (NOT $4 OR base_system_prompt_cipher IS NULL)",
            persona_id,
            content,
            key_version,
            initial_only,
        )

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[asyncpg.Connection]:
        try:
            async with self._pool.acquire(timeout=3) as connection:
                yield connection
        except (
            asyncpg.PostgresError,
            OSError,
            TimeoutError,
            InvalidTag,
            InvalidUnwrap,
            KeyError,
        ):
            raise ChatUnavailable from None

    async def _conversation_from_row(
        self, connection: asyncpg.Connection, row: asyncpg.Record
    ) -> Conversation:
        data = dict(row)
        preview: str | None = None
        preview_row = await connection.fetchrow(
            """SELECT id, content_cipher, key_version FROM message
               WHERE conversation_id = $1 AND role = 'user'
               ORDER BY sequence DESC LIMIT 1""",
            row["id"],
        )
        if preview_row is not None and preview_row["content_cipher"] is not None:
            preview = self._read_text(preview_row, preview_row["id"])[:120]
        data["preview"] = preview
        character_id = await connection.fetchval(
            "SELECT character_id FROM conversation WHERE id=$1", row["id"]
        )
        if character_id is not None:
            from pda_persistence.characters import bundle_from_row

            bundle = await connection.fetchrow(
                """SELECT b.*, p.core_version, t.tone, t.base_system_prompt_cipher, t.base_system_prompt_key_version FROM character_bundle b
                JOIN persona p ON p.id=b.persona_id JOIN persona_traits t ON t.persona_id=p.id WHERE b.id=$1""",
                character_id,
            )
            value = bundle_from_row(
                dict(bundle),
                system_prompt=self.personality_base(bundle, bundle["persona_id"]),
            )
            data.update(
                character_id=character_id,
                bundle_version=value.version,
                character=value.model_dump(mode="json"),
                persona_name=value.name,
            )
        return Conversation.model_validate(data)

    async def _active(
        self, connection: asyncpg.Connection, owner_id: UUID
    ) -> Conversation:
        row = await connection.fetchrow(
            f"""{_CONVERSATION_SELECT}
               WHERE c.owner_id = $1 AND c.active
               GROUP BY c.id, p.name""",
            owner_id,
        )
        if row is None:
            raise ChatMissing
        return await self._conversation_from_row(connection, row)

    async def active(self, owner_id: UUID) -> Conversation:
        async with self._connection() as connection:
            return await self._active(connection, owner_id)

    async def conversations(
        self, owner_id: UUID, limit: int, *, after: int = 0
    ) -> list[Conversation]:
        async with self._connection() as connection:
            rows = await connection.fetch(
                f"""{_CONVERSATION_SELECT}
                   WHERE c.owner_id = $1
                   GROUP BY c.id, p.name
                   ORDER BY c.active DESC, last_activity DESC, c.created_at DESC
                   OFFSET $2 LIMIT $3""",
                owner_id,
                after,
                limit,
            )
            return [await self._conversation_from_row(connection, row) for row in rows]

    async def conversation(self, owner_id: UUID, conversation_id: UUID) -> Conversation:
        async with self._connection() as connection:
            return await self._conversation_by_id(connection, owner_id, conversation_id)

    async def active_snapshot(self, owner_id: UUID) -> ActiveSnapshot:
        """Persona/character snapshot of the active conversation for temporary mode."""
        async with self._connection() as connection:
            row = await connection.fetchrow(
                """SELECT c.persona_id, p.name AS persona_name, p.core_version,
                          t.tone, t.base_system_prompt_cipher,
                          t.base_system_prompt_key_version, c.character_id,
                          ps.tone_tags, ps.tastes, ps.habits,
                          ps.relationship_warmth, ps.relationship_playfulness,
                          ps.relationship_formality
                   FROM conversation c
                   JOIN persona p ON p.id = c.persona_id
                   JOIN persona_traits t ON t.persona_id = p.id
                   LEFT JOIN personality_state ps ON ps.persona_id = p.id
                   WHERE c.owner_id = $1 AND c.active""",
                owner_id,
            )
            if row is None:
                raise ChatMissing
            snapshot = ActiveSnapshot(
                persona_id=row["persona_id"],
                persona_name=row["persona_name"],
                core_version=row["core_version"],
                tone=row["tone"],
                system_prompt=self.personality_base(row, row["persona_id"]),
                personality_expression=_personality_expression(row),
                character_id=row["character_id"],
            )
            if row["character_id"] is not None:
                bundle = await connection.fetchrow(
                    """SELECT b.*, p.core_version, t.tone, t.base_system_prompt_cipher,
                              t.base_system_prompt_key_version
                       FROM character_bundle b
                       JOIN persona p ON p.id = b.persona_id
                       JOIN persona_traits t ON t.persona_id = p.id
                       WHERE b.id = $1""",
                    row["character_id"],
                )
                if bundle is not None:
                    from pda_persistence.characters import bundle_from_row

                    value = bundle_from_row(
                        dict(bundle),
                        system_prompt=self.personality_base(
                            bundle, bundle["persona_id"]
                        ),
                    )
                    snapshot = snapshot.model_copy(
                        update={
                            "bundle_version": value.version,
                            "character": value.model_dump(mode="json"),
                            "persona_name": value.name,
                        }
                    )
            return snapshot

    async def active_pending_jobs(self, owner_id: UUID) -> int:
        async with self._connection() as connection:
            conversation_id = await connection.fetchval(
                "SELECT id FROM conversation WHERE owner_id=$1 AND active",
                owner_id,
            )
            if conversation_id is None:
                return 0
            return await self._pending_jobs(connection, conversation_id)

    async def ensure_owner_conversation(self, owner_id: UUID) -> Conversation:
        """Ensure the single registered owner has the default Main persona and active conversation."""
        async with self._connection() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(8162292)")
            existing = await connection.fetchrow(
                """SELECT c.id, c.persona_id, p.name AS persona_name, c.created_at, c.version
                       FROM conversation c JOIN persona p ON p.id = c.persona_id
                       WHERE c.owner_id = $1 AND c.active""",
                owner_id,
            )
            if existing is not None:
                return await self._active(connection, owner_id)
            persona_id = await connection.fetchval(
                "SELECT id FROM persona WHERE owner_id = $1", owner_id
            )
            if persona_id is None:
                persona_id = uuid4()
                await connection.execute(
                    "INSERT INTO persona (id, owner_id, name, core_version) VALUES ($1, $2, 'Main', 1)",
                    persona_id,
                    owner_id,
                )
                await connection.execute(
                    "INSERT INTO persona_traits (persona_id, tone) VALUES ($1, 'concise and kind')",
                    persona_id,
                )
            await connection.execute(
                "INSERT INTO conversation (id, owner_id, persona_id) VALUES ($1, $2, $3)",
                uuid4(),
                owner_id,
                persona_id,
            )
            return await self._active(connection, owner_id)

    async def _record_heartbeat(
        self, connection: asyncpg.Connection, worker_id: UUID, status: WorkerStatus
    ) -> None:
        await connection.execute(
            """INSERT INTO worker_heartbeat (role, instance_id, observed_at, status)
               VALUES ('agent', $1, clock_timestamp(), $2)
               ON CONFLICT (role) DO UPDATE SET instance_id = EXCLUDED.instance_id,
                   observed_at = EXCLUDED.observed_at, status = EXCLUDED.status""",
            worker_id,
            status,
        )

    async def record_worker_heartbeat(
        self, worker_id: UUID, status: WorkerStatus
    ) -> None:
        async with self._connection() as connection:
            await self._record_heartbeat(connection, worker_id, status)

    async def worker_health(self) -> WorkerHealth:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                """SELECT status, EXTRACT(EPOCH FROM clock_timestamp() - observed_at)::float8
                                  AS heartbeat_age_seconds
                   FROM worker_heartbeat WHERE role = 'agent'"""
            )
        if row is None:
            return WorkerHealth(status=None, heartbeat_age_seconds=None)
        return WorkerHealth.model_validate(dict(row))

    async def job_counts(self, owner_id: UUID) -> dict[TurnState, int]:
        async with self._connection() as connection:
            active = await self._active(connection, owner_id)
            rows = await connection.fetch(
                """SELECT state, count(*) AS jobs FROM chat_job
                   WHERE conversation_id = $1 GROUP BY state""",
                active.id,
            )
            return {row["state"]: row["jobs"] for row in rows}

    def _read_text(self, row: asyncpg.Record, record_id: UUID) -> str:
        return self._cipher.decrypt(
            row["content_cipher"], row["key_version"], record_id.bytes
        )

    async def messages(
        self,
        owner_id: UUID,
        after: int,
        limit: int,
        *,
        conversation_id: UUID | None = None,
        all_conversations: bool = False,
        query: str | None = None,
        from_at: datetime | None = None,
        to_at: datetime | None = None,
    ) -> list[Message]:
        async with self._connection() as connection:
            clauses: list[str] = []
            params: list[object] = []

            if all_conversations:
                params.append(owner_id)
                clauses.append(f"c.owner_id = ${len(params)}")
            else:
                if conversation_id is not None:
                    owned = await connection.fetchval(
                        "SELECT id FROM conversation WHERE id = $1 AND owner_id = $2",
                        conversation_id,
                        owner_id,
                    )
                    if owned is None:
                        raise ChatMissing
                    target_id = conversation_id
                else:
                    target_id = (await self._active(connection, owner_id)).id
                params.append(target_id)
                clauses.append(f"m.conversation_id = ${len(params)}")
                params.append(after)
                clauses.append(f"m.sequence > ${len(params)}")

            if from_at is not None:
                params.append(from_at)
                clauses.append(f"m.created_at >= ${len(params)}")
            if to_at is not None:
                params.append(to_at)
                clauses.append(f"m.created_at <= ${len(params)}")

            where_sql = " AND ".join(clauses)
            order_sql = (
                "m.created_at DESC, m.sequence DESC"
                if all_conversations
                else "m.sequence ASC"
            )
            # When keyword search runs over encrypted message text, scan bounded owner rows in memory.
            offset_sql = ""
            if all_conversations and not query and after > 0:
                params.append(after)
                offset_sql = f" OFFSET ${len(params)}"
            sql_limit = 1000 if query else limit
            params.append(sql_limit)
            rows = await connection.fetch(
                f"""SELECT m.*, j.state, j.error_code
                    FROM message m
                    JOIN chat_job j ON j.id = m.turn_id
                    JOIN conversation c ON c.id = m.conversation_id
                    WHERE {where_sql}
                    ORDER BY {order_sql}
                    {offset_sql}
                    LIMIT ${len(params)}""",
                *params,
            )
            needle = query.lower() if query else None
            results: list[Message] = []
            skipped = 0
            for row in rows:
                expired = row["content_cipher"] is None
                text = "" if expired else self._read_text(row, row["id"])
                if needle is not None and needle not in text.lower():
                    continue
                if all_conversations and query and skipped < after:
                    skipped += 1
                    continue
                results.append(
                    Message.model_validate(
                        {**dict(row), "text": text, "expired": expired}
                    )
                )
                if len(results) >= limit:
                    break
            return results

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[ChatEvent]:
        async with self._connection() as connection:
            active = await self._active(connection, owner_id)
            rows = await connection.fetch(
                """SELECT * FROM chat_outbox WHERE conversation_id = $1 AND seq > $2
                   ORDER BY seq LIMIT $3""",
                active.id,
                after,
                limit,
            )
            return [
                CHAT_EVENT.validate_python(
                    {
                        **dict(row),
                        "payload": {
                            **(
                                {"text": self._read_text(row, row["event_id"])}
                                if row["content_cipher"]
                                else {}
                            ),
                            **(
                                {"code": row["error_code"]}
                                if row["error_code"] is not None
                                else {}
                            ),
                        },
                    }
                )
                for row in rows
            ]

    async def _event(
        self,
        connection: asyncpg.Connection,
        turn: Turn,
        event_type: EventType,
        *,
        delta: str | None = None,
        code: str | None = None,
    ) -> None:
        event_id = uuid4()
        content, key_version = (
            self._cipher.encrypt(delta, event_id.bytes)
            if delta is not None
            else (None, None)
        )
        await connection.execute(
            """WITH next AS (
                   UPDATE conversation SET event_sequence = event_sequence + 1
                   WHERE id = $1 RETURNING event_sequence
               )
               INSERT INTO chat_outbox
                   (conversation_id, seq, event_id, stream_id, trace_id, type,
                    content_cipher, key_version, error_code)
               SELECT $1, event_sequence, $2, $3, $4, $5, $6, $7, $8 FROM next""",
            turn.conversation_id,
            event_id,
            turn.id,
            turn.trace_id,
            event_type,
            content,
            key_version,
            code,
        )

    async def _retention_days(
        self, connection: asyncpg.Connection, owner_id: UUID | None
    ) -> int:
        if owner_id is None:
            return DEFAULT_RETENTION_DAYS
        days = await connection.fetchval(
            "SELECT retention_days FROM retention_policy WHERE owner_id=$1",
            owner_id,
        )
        return int(days) if days is not None else DEFAULT_RETENTION_DAYS

    async def _message(
        self,
        connection: asyncpg.Connection,
        turn: Turn,
        sequence: int,
        role: ChatRole,
        text: str,
        *,
        owner_id: UUID | None = None,
    ) -> None:
        message_id = uuid4()
        content, key_version = self._cipher.encrypt(text, message_id.bytes)
        days = await self._retention_days(connection, owner_id)
        await connection.execute(
            """INSERT INTO message
                   (id, conversation_id, turn_id, sequence, role, content_cipher,
                    key_version, expires_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7,
                       now() + make_interval(days => $8))""",
            message_id,
            turn.conversation_id,
            turn.id,
            sequence,
            role,
            content,
            key_version,
            days,
        )

    async def _next_message(
        self, connection: asyncpg.Connection, conversation_id: UUID
    ) -> int:
        return await connection.fetchval(
            """UPDATE conversation
               SET message_sequence = message_sequence + 1, version = version + 1
               WHERE id = $1 RETURNING message_sequence""",
            conversation_id,
        )

    async def submit(
        self, owner_id: UUID, key: UUID, text: str, trace_id: UUID
    ) -> Turn:
        async with self._connection() as connection, connection.transaction():
            active = await self._active(connection, owner_id)
            await connection.fetchval(
                "SELECT id FROM conversation WHERE id = $1 FOR UPDATE", active.id
            )
            prior = await connection.fetchrow(
                """SELECT j.*, m.id AS message_id, m.content_cipher, m.key_version
                   FROM chat_job j JOIN message m ON m.turn_id = j.id AND m.role = 'user'
                   WHERE j.conversation_id = $1 AND j.idempotency_key = $2""",
                active.id,
                key,
            )
            if prior is not None:
                if self._read_text(prior, prior["message_id"]) != text:
                    raise ChatConflict
                return Turn.model_validate(dict(prior))

            pending = await connection.fetchval(
                """SELECT count(*) FROM chat_job WHERE conversation_id = $1
                   AND state IN ('queued', 'running')""",
                active.id,
            )
            if pending >= 16:
                raise ChatCapacity

            sequence = await self._next_message(connection, active.id)
            row = await connection.fetchrow(
                """INSERT INTO chat_job
                       (id, conversation_id, input_sequence, idempotency_key, trace_id, state)
                   VALUES ($1, $2, $3, $4, $5, 'queued') RETURNING *""",
                uuid4(),
                active.id,
                sequence,
                key,
                trace_id,
            )
            turn = Turn.model_validate(dict(row))
            await self._message(
                connection, turn, sequence, "user", text, owner_id=owner_id
            )
            await self._event(connection, turn, "chat.queued")
            return turn

    async def cancel(self, owner_id: UUID, turn_id: UUID) -> Turn:
        async with self._connection() as connection, connection.transaction():
            active = await self._active(connection, owner_id)
            row = await connection.fetchrow(
                "SELECT * FROM chat_job WHERE id = $1 AND conversation_id = $2 FOR UPDATE",
                turn_id,
                active.id,
            )
            if row is None:
                raise ChatMissing
            turn = Turn.model_validate(dict(row))
            if turn.state == "queued":
                return await self._finish(connection, turn, "chat.cancelled")
            if turn.state == "running" and not row["cancel_requested"]:
                row = await connection.fetchrow(
                    """UPDATE chat_job SET cancel_requested = true, version = version + 1
                       WHERE id = $1 RETURNING *""",
                    turn_id,
                )
                return Turn.model_validate(dict(row))
            return turn

    @asynccontextmanager
    async def worker_lock(self) -> AsyncGenerator[bool]:
        async with self._connection() as connection:
            # The pool resets session locks on release and PostgreSQL releases them on death.
            yield await connection.fetchval("SELECT pg_try_advisory_lock(8162291)")

    async def claim(self, owner_id: UUID, worker_id: UUID) -> Claim | None:
        async with self._connection() as connection, connection.transaction():
            active = await self._active(connection, owner_id)
            running = await connection.fetchrow(
                """SELECT *, lease_until < clock_timestamp() AS expired FROM chat_job
                   WHERE conversation_id = $1 AND state = 'running' FOR UPDATE""",
                active.id,
            )
            if running is not None:
                if not running["expired"]:
                    return None
                await self._finish(
                    connection,
                    Turn.model_validate(dict(running)),
                    "chat.failed",
                    code="worker_interrupted",
                )
                # Release the conversation row before claiming any other job.
                return None
            row = await connection.fetchrow(
                """SELECT j.*, p.core_version, t.tone, t.base_system_prompt_cipher,
                          t.base_system_prompt_key_version, c.persona_id, c.character_id,
                          ps.tone_tags, ps.tastes, ps.habits,
                          ps.relationship_warmth, ps.relationship_playfulness,
                          ps.relationship_formality
                   FROM chat_job j
                   JOIN conversation c ON c.id = j.conversation_id
                   JOIN persona p ON p.id = c.persona_id
                   JOIN persona_traits t ON t.persona_id = p.id
                   LEFT JOIN personality_state ps ON ps.persona_id = p.id
                   WHERE j.conversation_id = $1 AND j.state = 'queued'
                   ORDER BY j.input_sequence LIMIT 1 FOR UPDATE OF j""",
                active.id,
            )
            if row is None:
                return None
            updated = await connection.fetchrow(
                """UPDATE chat_job SET state = 'running', checkpoint = 'provider_started',
                       lease_owner = $2, lease_until = clock_timestamp() + interval '8 seconds',
                       version = version + 1 WHERE id = $1 RETURNING *""",
                row["id"],
                worker_id,
            )
            request_id = uuid4()
            await connection.execute(
                "INSERT INTO chat_attempt (id, job_id, worker_id) VALUES ($1,$2,$3)",
                request_id,
                row["id"],
                worker_id,
            )
            turn = Turn.model_validate(dict(updated))
            await self._event(connection, turn, "chat.started")
            return Claim(
                turn,
                request_id,
                worker_id,
                row["input_sequence"],
                row["core_version"],
                row["tone"],
                self.personality_base(row, row["persona_id"]),
                row["persona_id"],
                row["character_id"],
                _personality_expression(row),
                owner_id=owner_id,
            )

    async def context(self, claim: Claim) -> list[tuple[ChatRole, str]]:
        async with self._connection() as connection:
            rows = await connection.fetch(
                """SELECT m.* FROM message m JOIN chat_job j ON m.turn_id = j.id
                   WHERE m.conversation_id = $1 AND m.content_cipher IS NOT NULL AND
                         (m.turn_id = $2 OR (j.input_sequence < $3 AND j.state = 'succeeded'))
                   ORDER BY j.input_sequence DESC, m.sequence DESC LIMIT 20""",
                claim.turn.conversation_id,
                claim.turn.id,
                claim.input_sequence,
            )
            return [
                (row["role"], self._read_text(row, row["id"])) for row in reversed(rows)
            ]

    async def _lease(self, connection: asyncpg.Connection, claim: Claim) -> bool:
        row = await connection.fetchrow(
            """SELECT cancel_requested FROM chat_job WHERE id = $1 AND lease_owner = $2
               AND state = 'running' AND lease_until > clock_timestamp() FOR UPDATE""",
            claim.turn.id,
            claim.worker_id,
        )
        if row is None:
            raise ChatUnavailable
        return row["cancel_requested"]

    async def renew_lease(self, claim: Claim) -> bool:
        """Extend only the current, unexpired owner; stale writers stay fenced."""
        async with self._connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                """UPDATE chat_job
                   SET lease_until = clock_timestamp() + interval '8 seconds'
                   WHERE id = $1 AND lease_owner = $2 AND state = 'running'
                     AND lease_until > clock_timestamp()
                   RETURNING cancel_requested""",
                claim.turn.id,
                claim.worker_id,
            )
            if row is None:
                raise ChatUnavailable
            await self._record_heartbeat(connection, claim.worker_id, "ready")
            return row["cancel_requested"]

    async def _delta_event(
        self, claim: Claim, event_type: EventType, text: str
    ) -> bool:
        async with self._connection() as connection, connection.transaction():
            if await self._lease(connection, claim):
                return False
            await self._record_heartbeat(connection, claim.worker_id, "ready")
            await self._event(connection, claim.turn, event_type, delta=text)
            return True

    async def delta(self, claim: Claim, text: str) -> bool:
        return await self._delta_event(claim, "chat.delta", text)

    async def voice(self, claim: Claim, text: str) -> bool:
        return await self._delta_event(claim, "chat.voice", text)

    async def finish(
        self,
        claim: Claim,
        event_type: EventType,
        *,
        reply: str | None = None,
        code: str | None = None,
    ) -> None:
        async with self._connection() as connection, connection.transaction():
            cancelled = await self._lease(connection, claim)
            if cancelled and event_type == "chat.completed":
                event_type, reply = "chat.cancelled", None
            if reply is not None:
                sequence = await self._next_message(
                    connection, claim.turn.conversation_id
                )
                await self._message(
                    connection,
                    claim.turn,
                    sequence,
                    "assistant",
                    reply,
                    owner_id=claim.owner_id,
                )
            await self._finish(connection, claim.turn, event_type, code=code)

    async def _finish(
        self,
        connection: asyncpg.Connection,
        turn: Turn,
        event_type: EventType,
        *,
        code: str | None = None,
    ) -> Turn:
        state = {
            "chat.completed": "succeeded",
            "chat.failed": "failed",
            "chat.cancelled": "cancelled",
        }[event_type]
        row = await connection.fetchrow(
            """UPDATE chat_job SET state = $2, checkpoint = 'terminal', lease_owner = NULL,
                       lease_until = NULL, version = version + 1, error_code = $3
               WHERE id = $1 RETURNING *""",
            turn.id,
            state,
            code,
        )
        await connection.execute(
            "UPDATE chat_attempt SET ended_at = now(), error_code = $2 WHERE job_id = $1",
            turn.id,
            code,
        )
        await self._event(connection, turn, event_type, code=code)
        return Turn.model_validate(dict(row))

    async def _insert_active(
        self,
        connection: asyncpg.Connection,
        owner_id: UUID,
        persona_id: UUID,
        character_id: UUID | None,
    ) -> None:
        await connection.execute(
            """INSERT INTO conversation (id, owner_id, persona_id, character_id)
               VALUES ($1, $2, $3, $4)""",
            uuid4(),
            owner_id,
            persona_id,
            character_id,
        )

    async def _conversation_by_id(
        self, connection: asyncpg.Connection, owner_id: UUID, conversation_id: UUID
    ) -> Conversation:
        row = await connection.fetchrow(
            f"""{_CONVERSATION_SELECT}
               WHERE c.owner_id = $1 AND c.id = $2
               GROUP BY c.id, p.name""",
            owner_id,
            conversation_id,
        )
        if row is None:
            raise ChatMissing
        return await self._conversation_from_row(connection, row)

    async def _pending_jobs(
        self, connection: asyncpg.Connection, conversation_id: UUID
    ) -> int:
        return int(
            await connection.fetchval(
                """SELECT count(*) FROM chat_job WHERE conversation_id = $1
                   AND state IN ('queued', 'running')""",
                conversation_id,
            )
        )

    async def archive_conversation(
        self, owner_id: UUID, conversation_id: UUID, now: datetime
    ) -> Conversation:
        """Archive a conversation. Archiving the active one starts a fresh active one."""
        async with self._connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                """SELECT * FROM conversation WHERE id=$1 AND owner_id=$2 FOR UPDATE""",
                conversation_id,
                owner_id,
            )
            if row is None:
                raise ChatMissing
            if row["active"]:
                if await self._pending_jobs(connection, conversation_id) > 0:
                    raise ChatConflict
                await connection.execute(
                    """UPDATE conversation
                       SET active=false, status='archived', archived_at=$2,
                           version=version+1
                       WHERE id=$1""",
                    conversation_id,
                    now,
                )
                await self._insert_active(
                    connection, owner_id, row["persona_id"], row["character_id"]
                )
            elif row["status"] != "archived":
                await connection.execute(
                    """UPDATE conversation
                       SET status='archived', archived_at=$2, version=version+1
                       WHERE id=$1""",
                    conversation_id,
                    now,
                )
            return await self._conversation_by_id(connection, owner_id, conversation_id)

    async def delete_conversation(
        self, owner_id: UUID, conversation_id: UUID, now: datetime
    ) -> None:
        """Manually delete a conversation original and propagate its tombstone."""
        async with self._connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                """SELECT * FROM conversation WHERE id=$1 AND owner_id=$2 FOR UPDATE""",
                conversation_id,
                owner_id,
            )
            if row is None:
                raise ChatMissing
            if await self._pending_jobs(connection, conversation_id) > 0:
                raise ChatConflict
            await connection.execute(
                "UPDATE memory_source SET source_deleted=true WHERE conversation_id=$1",
                conversation_id,
            )
            await connection.execute(
                """DELETE FROM chat_attempt
                   WHERE job_id IN (SELECT id FROM chat_job WHERE conversation_id=$1)""",
                conversation_id,
            )
            await connection.execute(
                "DELETE FROM chat_outbox WHERE conversation_id=$1", conversation_id
            )
            message_count = int(
                await connection.fetchval(
                    "SELECT count(*) FROM message WHERE conversation_id=$1",
                    conversation_id,
                )
            )
            # message references chat_job(turn_id), so remove messages first.
            await connection.execute(
                "DELETE FROM message WHERE conversation_id=$1", conversation_id
            )
            await connection.execute(
                "DELETE FROM chat_job WHERE conversation_id=$1", conversation_id
            )
            await connection.execute(
                "DELETE FROM conversation WHERE id=$1", conversation_id
            )
            scope_kind = (
                "character" if row["character_id"] is not None else "owner_shared"
            )
            await connection.execute(
                """INSERT INTO deletion_tombstone
                       (entity_type, entity_id, deleted_at, scope_kind, version,
                        propagation_state)
                   VALUES ('conversation', $1, $2, $3, $4, 'propagated')
                   ON CONFLICT (entity_type, entity_id) DO UPDATE
                   SET deleted_at=EXCLUDED.deleted_at,
                       version=EXCLUDED.version,
                       propagation_state='propagated'""",
                conversation_id,
                now,
                scope_kind,
                int(row["version"]) + 1,
            )
            await connection.execute(
                """INSERT INTO outbox
                       (event_id, owner_id, topic, entity_type, entity_id, payload,
                        schema_version, created_at)
                   VALUES ($1, $2, 'conversation.deleted', 'conversation', $3,
                           $4::jsonb, 1, $5)""",
                uuid4(),
                owner_id,
                conversation_id,
                json.dumps(
                    {
                        "message_count": message_count,
                        "scope_kind": scope_kind,
                        "character_id": (
                            str(row["character_id"])
                            if row["character_id"] is not None
                            else None
                        ),
                    }
                ),
                now,
            )
            if row["active"]:
                await self._insert_active(
                    connection, owner_id, row["persona_id"], row["character_id"]
                )

    async def recalculate_expiry(
        self, owner_id: UUID, retention_days: int, now: datetime
    ) -> int:
        """Apply a newly selected retention period to unexpired originals."""
        del now
        async with self._connection() as connection, connection.transaction():
            result = await connection.execute(
                """UPDATE message m
                   SET expires_at = m.created_at + make_interval(days => $2)
                   FROM conversation c
                   WHERE m.conversation_id = c.id AND c.owner_id = $1
                     AND m.expired_at IS NULL""",
                owner_id,
                retention_days,
            )
        return int(result.split()[-1]) if result else 0

    async def cleanup_expired(self, owner_id: UUID, now: datetime) -> CleanupResult:
        """Expire originals past TTL, mark provenance, prune outbox text, archive stale conversations."""
        async with self._connection() as connection, connection.transaction():
            policy = await connection.fetchrow(
                """SELECT retention_days, archive_days FROM retention_policy
                   WHERE owner_id=$1""",
                owner_id,
            )
            retention_days = (
                int(policy["retention_days"])
                if policy is not None
                else DEFAULT_RETENTION_DAYS
            )
            archive_days = policy["archive_days"] if policy is not None else None
            expired = await connection.fetch(
                """WITH due AS (
                       SELECT m.id FROM message m
                       JOIN conversation c ON c.id = m.conversation_id
                       WHERE c.owner_id = $1 AND m.expired_at IS NULL
                         AND m.expires_at IS NOT NULL AND m.expires_at <= $2
                       FOR UPDATE OF m
                   )
                   UPDATE message m
                   SET content_cipher = NULL, key_version = NULL, expired_at = $2
                   FROM due WHERE m.id = due.id
                   RETURNING m.id, m.turn_id""",
                owner_id,
                now,
            )
            if expired:
                await connection.execute(
                    """UPDATE memory_source SET source_deleted = true
                       WHERE message_id = ANY($1::uuid[])
                          OR turn_id = ANY($2::uuid[])""",
                    [row["id"] for row in expired],
                    [row["turn_id"] for row in expired],
                )
            cutoff = now - timedelta(days=retention_days)
            pruned = await connection.execute(
                """DELETE FROM chat_outbox o USING conversation c
                   WHERE o.conversation_id = c.id AND c.owner_id = $1
                     AND o.content_cipher IS NOT NULL AND o.occurred_at <= $2""",
                owner_id,
                cutoff,
            )
            pruned_count = int(pruned.split()[-1]) if pruned else 0
            archived_count = 0
            if archive_days is not None:
                cutoff_archive = now - timedelta(days=int(archive_days))
                archived = await connection.fetch(
                    """WITH stale AS (
                           SELECT c.id FROM conversation c
                           LEFT JOIN message m ON m.conversation_id = c.id
                           WHERE c.owner_id = $1 AND NOT c.active AND c.status = 'open'
                           GROUP BY c.id
                           HAVING COALESCE(MAX(m.created_at), c.created_at) <= $2
                       )
                       UPDATE conversation
                       SET status = 'archived', archived_at = $3, version = version + 1
                       FROM stale WHERE conversation.id = stale.id
                       RETURNING conversation.id""",
                    owner_id,
                    cutoff_archive,
                    now,
                )
                archived_count = len(archived)
                # Auto-archive a stale active conversation and start a fresh one.
                stale_active = await connection.fetchrow(
                    """SELECT c.id, c.persona_id, c.character_id
                       FROM conversation c
                       WHERE c.owner_id = $1 AND c.active
                         AND COALESCE(
                             (SELECT MAX(m.created_at) FROM message m
                              WHERE m.conversation_id = c.id), c.created_at
                         ) <= $2
                       FOR UPDATE OF c""",
                    owner_id,
                    cutoff_archive,
                )
                if (
                    stale_active is not None
                    and await self._pending_jobs(connection, stale_active["id"]) == 0
                ):
                    await connection.execute(
                        """UPDATE conversation
                           SET active=false, status='archived', archived_at=$2,
                               version=version+1
                           WHERE id=$1""",
                        stale_active["id"],
                        now,
                    )
                    await self._insert_active(
                        connection,
                        owner_id,
                        stale_active["persona_id"],
                        stale_active["character_id"],
                    )
                    archived_count += 1
        return CleanupResult(
            messages_expired=len(expired),
            conversations_archived=archived_count,
            outbox_events_pruned=pruned_count,
        )
