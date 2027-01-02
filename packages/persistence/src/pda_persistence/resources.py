import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from pda_file_storage import FileStorageProvider
from pda_persistence.alembic_runner import MigrationError, require_head
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.postgres import PostgresChat
from pda_persistence.settings import ChatCipher, ChatSettings


class Wakeup:
    """Redis signals can be lost. The worker always polls PostgreSQL."""

    def __init__(self, redis: Redis, owner_id: UUID, *, key_prefix: str = "") -> None:
        self._redis = redis
        self._key = f"{key_prefix}pda:chat:{owner_id}:wakeup"
        self._warned_unavailable = False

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
            if not self._warned_unavailable:
                self._warned_unavailable = True
                logging.getLogger(__name__).warning("chat_wakeup_unavailable")
        else:
            self._warned_unavailable = False

    async def wait(self, timeout: float = 1.0) -> None:
        try:
            await asyncio.wait_for(
                self._redis.blpop(self._key, timeout=timeout),
                timeout=max(timeout * 1.5, timeout + 0.5),
            )
        except RedisError, OSError, TimeoutError:
            await asyncio.sleep(timeout)


@asynccontextmanager
async def open_chat(
    settings: ChatSettings,
    file_storage: FileStorageProvider | None = None,
) -> AsyncGenerator[tuple[PostgresChat, Wakeup]]:
    cipher = ChatCipher.read(settings.chat_keys_ref, settings.active_key_version)
    dsn = settings.postgres_ref.read_text().strip()
    redis = Redis.from_url(
        settings.redis_ref.read_text().strip(),
        socket_connect_timeout=1,
        socket_timeout=2,
    )
    engine = create_engine(dsn, pool_size=8, pool_timeout=3, command_timeout=3)
    try:
        try:
            await require_head(dsn)
        except MigrationError as error:
            raise RuntimeError(str(error)) from error
        except SQLAlchemyError, OSError, TimeoutError:
            raise RuntimeError("Unsupported primary chat schema") from None
        async with redis:
            yield (
                PostgresChat(
                    create_sessionmaker(engine), cipher, file_storage=file_storage
                ),
                Wakeup(redis, settings.owner_id),
            )
    finally:
        await engine.dispose()
