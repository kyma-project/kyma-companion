import time
from typing import Annotated, Protocol, cast, runtime_checkable
from urllib.parse import quote

from fastapi import Depends
from redis.asyncio import Redis as AsyncRedis

from services.redis import Redis, get_redis
from utils.logging import get_logger
from utils.settings import REDIS_TTL

logger = get_logger(__name__)

_ENCRYPTION_CACHE_KEY_PREFIX = "encryption:session_id:"
_NONCE_KEY_PREFIX = "encryption:nonce:"


class IRedisService(Protocol):
    """Protocol for services that can provide a Redis connection."""

    def get_connection(self) -> AsyncRedis:
        """Return an active Redis connection."""


@runtime_checkable
class IEncryptionCache(Protocol):
    """Protocol for services that can store and retrieve session public keys."""

    async def save_client_public_key(self, session_id: str, public_key: str) -> None:
        """Persist a client public key."""

    async def get_client_public_key(self, session_id: str) -> str | None:
        """Retrieve a client public key, or None if not found."""

    async def consume_nonce(self, session_id: str, nonce: bytes) -> bool:
        """Atomically record a nonce as used; return True only on its first use."""


class EncryptionCache:
    """Service for storing encryption-related session data in Redis."""

    def __init__(self, redis: IRedisService) -> None:
        """Initialize the cache with a Redis-backed service."""
        self._redis = redis

    async def save_client_public_key(self, session_id: str, public_key: str) -> None:
        """Persist a client public key in Redis using the configured TTL."""
        await self._redis.get_connection().set(
            name=f"{_ENCRYPTION_CACHE_KEY_PREFIX}{session_id}",
            value=public_key,
            ex=REDIS_TTL,
        )

    async def get_client_public_key(self, session_id: str) -> str | None:
        """Retrieve a client public key from Redis."""
        return cast(
            str | None,
            await self._redis.get_connection().get(
                name=f"{_ENCRYPTION_CACHE_KEY_PREFIX}{session_id}",
            ),
        )

    async def consume_nonce(self, session_id: str, nonce: bytes) -> bool:
        """Atomically record a nonce as used for the given session.

        Every encrypted credential envelope is single-use. The nonce is identified
        by its decoded bytes, so differently encoded representations of the same
        value map to the same record. The first use is registered with ``SET NX``,
        so concurrent duplicate submissions cannot both be treated as a first use.
        The record (holding the first-use timestamp) is kept for ``REDIS_TTL``,
        which is never shorter than the lifetime of the ECDH session the nonce
        belongs to.

        :param session_id: ECDH session identifier the nonce belongs to.
        :param nonce: Decoded nonce bytes.
        :returns: True on the first use of the nonce, False if it was already used.
        """
        key = f"{_NONCE_KEY_PREFIX}{quote(session_id, safe='')}:{nonce.hex()}"
        if await self._redis.get_connection().set(key, str(time.time()), nx=True, ex=REDIS_TTL):
            return True
        logger.warning("Rejected repeated encryption nonce")
        return False


def get_encryption_cache(
    redis: Annotated[Redis, Depends(get_redis)],
) -> EncryptionCache:
    """Create an :class:`EncryptionCache` instance for FastAPI dependency injection."""
    return EncryptionCache(redis=redis)
