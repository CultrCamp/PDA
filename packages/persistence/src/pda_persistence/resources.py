import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID

import asyncpg
from redis.asyncio import Redis
from redis.exceptions import RedisError

from pda_persistence.postgres import PostgresChat
from pda_persistence.settings import ChatCipher, ChatSettings


class Wakeup:
    """Redis signals can be lost. The worker always polls PostgreSQL."""

    def __init__(self, redis: Redis, owner_id: UUID, *, key_prefix: str = "") -> None:
        self._redis = redis
        self._key = f"{key_prefix}pda:chat:{owner_id}:wakeup"

    async def reachable(self) -> bool:
        try:
            return bool(await self._redis.ping())
        except RedisError, OSError:
            return False

    async def signal(self) -> None:
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.lpush(self._key, "1")
                pipe.ltrim(self._key, 0, 15)
                pipe.expire(self._key, 15)
                await pipe.execute()
        except RedisError, OSError:
            logging.getLogger(__name__).warning("chat_wakeup_unavailable")

    async def wait(self) -> None:
        try:
            await self._redis.blpop(self._key, timeout=1)
        except RedisError, OSError:
            await asyncio.sleep(1)


@asynccontextmanager
async def open_chat(
    settings: ChatSettings,
) -> AsyncGenerator[tuple[PostgresChat, Wakeup]]:
    cipher = ChatCipher.read(settings.chat_keys_ref, settings.active_key_version)
    redis = Redis.from_url(
        settings.redis_ref.read_text().strip(),
        socket_connect_timeout=1,
        socket_timeout=2,
    )
    async with (
        redis,
        asyncpg.create_pool(
            dsn=settings.postgres_ref.read_text().strip(),
            min_size=1,
            max_size=8,
            timeout=3,
            command_timeout=3,
            server_settings={"timezone": "UTC"},
        ) as pool,
    ):
        versions = await pool.fetch(
            "SELECT version FROM schema_version ORDER BY version"
        )
        if [row["version"] for row in versions] != [
            1,
            2,
            3,
            4,
            5,
            6,
            7,
            8,
            9,
            10,
            11,
            12,
            13,
            14,
            15,
        ]:
            raise RuntimeError("Unsupported primary chat schema")
        yield PostgresChat(pool, cipher), Wakeup(redis, settings.owner_id)
