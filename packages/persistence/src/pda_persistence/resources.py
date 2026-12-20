import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
from redis.asyncio import Redis
from redis.exceptions import RedisError

from pda_persistence.postgres import PostgresChat
from pda_persistence.settings import ChatCipher, ChatSettings


class Wakeup:
    """Redis signals can be lost. The worker always polls PostgreSQL."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def signal(self) -> None:
        try:
            await self._redis.lpush("pda:chat:wakeup", "1")
            await self._redis.ltrim("pda:chat:wakeup", 0, 15)
        except RedisError, OSError:
            logging.getLogger(__name__).warning("chat_wakeup_unavailable")

    async def wait(self) -> None:
        try:
            await self._redis.blpop("pda:chat:wakeup", timeout=1)
        except RedisError, OSError:
            await asyncio.sleep(1)


@asynccontextmanager
async def open_chat(
    settings: ChatSettings,
) -> AsyncIterator[tuple[PostgresChat, Wakeup]]:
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
        if [row["version"] for row in versions] != [settings.schema_version]:
            raise RuntimeError("Unsupported primary chat schema")
        yield PostgresChat(pool, cipher), Wakeup(redis)
