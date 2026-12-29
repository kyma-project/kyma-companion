"""Unit tests for services/encryption_cache.py."""

import asyncio
from unittest.mock import patch
from urllib.parse import quote

import fakeredis
import pytest
import pytest_asyncio

from services.encryption_cache import (
    _ENCRYPTION_CACHE_KEY_PREFIX,
    _NONCE_KEY_PREFIX,
    EncryptionCache,
    IEncryptionCache,
    get_encryption_cache,
)
from utils.settings import REDIS_TTL

_SESSION_ID = "test-session-id"
_NONCE = b"\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b"


def _nonce_key(session_id: str, nonce: bytes) -> str:
    """Build the expected Redis key for a nonce, mirroring the production logic."""
    return f"{_NONCE_KEY_PREFIX}{quote(session_id, safe='')}:{nonce.hex()}"


_PUBLIC_KEY = "test-public-key"
_FIXED_TIME = 1_000_000.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class MockRedisService:
    """Minimal IRedisService backed by FakeAsyncRedis for testing."""

    def __init__(self, connection: fakeredis.FakeAsyncRedis) -> None:
        self._connection = connection

    def get_connection(self) -> fakeredis.FakeAsyncRedis:
        return self._connection


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestEncryptionCache:
    @pytest_asyncio.fixture
    async def fake_redis(self) -> fakeredis.FakeAsyncRedis:
        async with fakeredis.FakeAsyncRedis(decode_responses=True) as client:
            yield client

    @pytest.fixture
    def cache(self, fake_redis: fakeredis.FakeAsyncRedis) -> EncryptionCache:
        return EncryptionCache(redis=MockRedisService(fake_redis))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "test_case, session_id, public_key",
        [
            pytest.param(
                "stores the public key at the correct Redis key with the configured TTL",
                "session-abc",
                "public-key-abc",
                id="session_abc",
            ),
            pytest.param(
                "uses a separate Redis key for a different session ID",
                "session-xyz",
                "public-key-xyz",
                id="session_xyz",
            ),
        ],
    )
    async def test_save_client_public_key(
        self,
        fake_redis: fakeredis.FakeAsyncRedis,
        cache: EncryptionCache,
        test_case: str,
        session_id: str,
        public_key: str,
    ):
        # When:
        await cache.save_client_public_key(session_id, public_key)

        # Then:
        stored = await fake_redis.get(f"{_ENCRYPTION_CACHE_KEY_PREFIX}{session_id}")
        assert stored == public_key, test_case
        ttl = await fake_redis.ttl(f"{_ENCRYPTION_CACHE_KEY_PREFIX}{session_id}")
        assert ttl == REDIS_TTL, test_case

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "test_case, stored_value, expected_result",
        [
            pytest.param(
                "returns the public key string when it exists in Redis",
                _PUBLIC_KEY,
                _PUBLIC_KEY,
                id="key_exists",
            ),
            pytest.param(
                "returns None when the session key is absent from Redis",
                None,
                None,
                id="key_absent",
            ),
        ],
    )
    async def test_get_client_public_key(
        self,
        fake_redis: fakeredis.FakeAsyncRedis,
        cache: EncryptionCache,
        test_case: str,
        stored_value: str | None,
        expected_result: str | None,
    ):
        # Given:
        if stored_value is not None:
            await fake_redis.set(f"{_ENCRYPTION_CACHE_KEY_PREFIX}{_SESSION_ID}", stored_value)

        # When:
        result = await cache.get_client_public_key(_SESSION_ID)

        # Then:
        assert result == expected_result, test_case

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "test_case, session_id, already_used, expected_result",
        [
            pytest.param(
                "returns True and stores the nonce timestamp on first use",
                _SESSION_ID,
                False,
                True,
                id="first_use",
            ),
            pytest.param(
                "returns False when the nonce was already used",
                _SESSION_ID,
                True,
                False,
                id="repeated_use",
            ),
            pytest.param(
                "handles a session_id containing colons without key ambiguity",
                "ns:pod:abc",
                False,
                True,
                id="session_id_with_colons",
            ),
        ],
    )
    async def test_consume_nonce(
        self,
        fake_redis: fakeredis.FakeAsyncRedis,
        cache: EncryptionCache,
        test_case: str,
        session_id: str,
        already_used: bool,
        expected_result: bool,
    ):
        # Given:
        nonce_key = _nonce_key(session_id, _NONCE)
        earlier = str(_FIXED_TIME - 10)
        if already_used:
            await fake_redis.set(nonce_key, earlier)

        # When:
        with patch("services.encryption_cache.time") as mock_time:
            mock_time.time.return_value = _FIXED_TIME
            result = await cache.consume_nonce(session_id, _NONCE)

        # Then:
        assert result == expected_result, test_case
        if already_used:
            # A rejected repeat never overwrites the original record.
            assert await fake_redis.get(nonce_key) == earlier, test_case
        else:
            # First use: the nonce is persisted with its timestamp and the replay-record TTL.
            assert await fake_redis.get(nonce_key) == str(_FIXED_TIME), test_case
            ttl = await fake_redis.ttl(nonce_key)
            assert 0 < ttl <= REDIS_TTL, test_case

    @pytest.mark.asyncio
    async def test_consume_nonce_rejects_second_use(self, cache: EncryptionCache):
        """The same nonce is accepted once and rejected on every later use."""
        assert await cache.consume_nonce(_SESSION_ID, _NONCE) is True
        assert await cache.consume_nonce(_SESSION_ID, _NONCE) is False
        assert await cache.consume_nonce(_SESSION_ID, _NONCE) is False

    @pytest.mark.asyncio
    async def test_consume_nonce_concurrent_duplicates_have_single_winner(self, cache: EncryptionCache):
        """Simultaneous submissions of the same nonce must not both count as first use."""
        results = await asyncio.gather(*(cache.consume_nonce(_SESSION_ID, _NONCE) for _ in range(10)))
        assert results.count(True) == 1

    @pytest.mark.asyncio
    async def test_consume_nonce_is_scoped_per_session_and_nonce(self, cache: EncryptionCache):
        """Fresh nonces in the same session, and the same nonce in another session, are independent."""
        assert await cache.consume_nonce(_SESSION_ID, _NONCE) is True
        assert await cache.consume_nonce(_SESSION_ID, b"\xff" * 12) is True
        assert await cache.consume_nonce("other-session", _NONCE) is True

    def test_encryption_cache_implements_iencryption_cache(self, fake_redis: fakeredis.FakeAsyncRedis):
        """EncryptionCache must satisfy the IEncryptionCache Protocol."""
        cache = EncryptionCache(redis=MockRedisService(fake_redis))
        assert isinstance(cache, IEncryptionCache)

    @pytest.mark.parametrize(
        "test_case",
        [
            pytest.param(
                "returns an EncryptionCache instance wrapping the provided Redis service",
                id="returns_encryption_cache",
            ),
        ],
    )
    def test_get_encryption_cache(
        self,
        fake_redis: fakeredis.FakeAsyncRedis,
        test_case: str,
    ):
        # Given:
        redis_service = MockRedisService(fake_redis)

        # When:
        cache = get_encryption_cache(redis=redis_service)

        # Then:
        assert isinstance(cache, EncryptionCache), test_case
        assert isinstance(cache, IEncryptionCache), test_case
        assert cache._redis is redis_service, test_case
