from __future__ import annotations

import hashlib
from typing import Protocol

import redis.asyncio as aioredis


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AuthStorePort(Protocol):
    """Порт хранилища счётчиков rate-limit и одноразовых токенов привязки."""

    async def ping(self) -> bool: ...

    async def increment_window(self, key: str, *, window_seconds: int) -> int: ...

    async def set_ephemeral(self, key: str, value: str, *, ttl_seconds: int) -> None: ...

    async def pop_ephemeral(self, key: str) -> str | None: ...

    async def aclose(self) -> None: ...


class RedisAuthStore:
    def __init__(self, client: aioredis.Redis) -> None:
        self._client = client

    async def ping(self) -> bool:
        return bool(await self._client.ping())

    async def increment_window(self, key: str, *, window_seconds: int) -> int:
        count = int(await self._client.incr(key))
        ttl = int(await self._client.ttl(key))
        if count == 1 or ttl < 0:
            await self._client.expire(key, window_seconds)
        return count

    async def set_ephemeral(self, key: str, value: str, *, ttl_seconds: int) -> None:
        await self._client.set(key, value, ex=ttl_seconds)

    async def pop_ephemeral(self, key: str) -> str | None:
        raw: object = await self._client.getdel(key)
        if raw is None:
            return None
        if isinstance(raw, bytes):
            return raw.decode("utf-8")
        return str(raw)

    async def aclose(self) -> None:
        await self._client.aclose()


__all__ = ["AuthStorePort", "RedisAuthStore", "hash_token"]
