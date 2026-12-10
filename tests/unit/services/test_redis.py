import ssl
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from redis.asyncio import Connection, SSLConnection

from services.redis import Redis, _get_redis_connection, get_redis


def _build_connection(monkeypatch, *, ssl_enabled: bool, host: str = "redis.example.com", username: str = ""):
    """Build the real Redis connection pool from patched settings, without any network access."""
    monkeypatch.setattr("services.redis.REDIS_HOST", host)
    monkeypatch.setattr("services.redis.REDIS_USER", username)
    monkeypatch.setattr("services.redis.REDIS_PASSWORD", "synthetic-password")
    monkeypatch.setattr("services.redis.REDIS_SSL_ENABLED", ssl_enabled)
    with patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected network access")):
        return _get_redis_connection().connection_pool


@pytest.mark.parametrize("username, expected_username", [("synthetic-acl-user", "synthetic-acl-user"), ("", None)])
def test_connection_uses_configured_acl_identity(monkeypatch, username, expected_username):
    """Configured ACL users reach the real Redis connection pool; empty users preserve password-only auth."""
    pool = _build_connection(monkeypatch, ssl_enabled=True, username=username)
    assert pool.connection_kwargs["username"] == expected_username
    assert pool.connection_kwargs["password"] == "synthetic-password"


def test_tls_keeps_verification_and_minimum_version(monkeypatch):
    """Enabling TLS must use a TLS connection with certificate and hostname verification and TLS 1.3 or later."""
    pool = _build_connection(monkeypatch, ssl_enabled=True)
    options = pool.connection_kwargs
    assert pool.connection_class is SSLConnection
    assert options["ssl_cert_reqs"] == "required"
    assert options["ssl_check_hostname"] is True
    assert options["ssl_ca_certs"] == "/etc/secret/ca.crt"
    assert options["ssl_min_version"] == ssl.TLSVersion.TLSv1_3


def test_plaintext_uses_plain_connection_without_tls_options(monkeypatch):
    """With TLS disabled the client must use a plain connection and carry no TLS options."""
    pool = _build_connection(monkeypatch, ssl_enabled=False)
    assert pool.connection_class is Connection
    assert not any(key.startswith("ssl_") and value for key, value in pool.connection_kwargs.items())


@pytest.mark.parametrize(
    "host, ssl_enabled, expect_warning",
    [
        ("redis.example.com", False, True),
        ("10.0.0.5", False, True),
        ("localhost", False, False),
        ("127.0.0.1", False, False),
        ("::1", False, False),
        ("redis.example.com", True, False),
    ],
)
def test_warns_only_for_plaintext_to_non_loopback_host(monkeypatch, host, ssl_enabled, expect_warning):
    """A plaintext connection to a non-loopback host is flagged; the message never contains the password."""
    with patch("services.redis.logger") as mock_logger:
        _build_connection(monkeypatch, ssl_enabled=ssl_enabled, host=host)
    assert mock_logger.warning.called is expect_warning
    if expect_warning:
        assert "synthetic-password" not in mock_logger.warning.call_args.args[0]


class TestRedis:
    @pytest.fixture(autouse=True)
    def mock_connection(self):
        with patch("services.redis.AsyncRedis") as mock:
            mock = MagicMock()
            yield mock

    @pytest.mark.parametrize(
        "test_case, connection_factory, expected",
        [
            ("No connection", None, False),
            (
                "Connection ready",
                MagicMock(return_value=MagicMock(ping=AsyncMock(return_value=True))),
                True,
            ),
            (
                "Connection not ready",
                MagicMock(return_value=MagicMock(ping=AsyncMock(return_value=False))),
                False,
            ),
            (
                "Connection fails with exception",
                MagicMock(return_value=MagicMock(ping=AsyncMock(side_effect=Exception("Connection error")))),
                False,
            ),
            (
                "Connection Factory fails with exception",
                MagicMock(side_effect=Exception("Connection error")),
                False,
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_is_connection_operational(self, test_case, connection_factory, expected):
        """
        Test the `is_connection_operational` method with various scenarios.

        This test verifies that the method correctly determines Redis readiness
        based on the connection state, `ping` result, and exceptions.
        """
        # When:
        redis = Redis(connection_factory)
        result = await redis.is_connection_operational()

        # Then:
        assert result == expected, f"Failed test case: {test_case}"

        # Clean up by resetting the instance.
        redis._reset_for_tests()

    @pytest.mark.parametrize(
        "test_case, connection, expected",
        [
            ("No connection", None, False),
            ("Connection exists", MagicMock(), True),
        ],
    )
    def test_has_connection(self, test_case, connection, expected):
        """
        Test the `has_connection` method with various scenarios.

        Verifies that the method correctly determines if a connection exists.
        """

        # Given:
        connection_factory = MagicMock(return_value=connection)

        # When:
        redis = Redis(connection_factory)
        result = redis.has_connection()

        # Then:
        assert result == expected, f"Failed test case: {test_case}"

        # Clean up by resetting the instance.
        redis._reset_for_tests()

    def test_reset(self):
        """
        Test the `reset` method of the Redis class.

        This test verifies that the reset method clears the singleton instance
        and any associated resources.
        """

        # Given:
        # Create a new instance.
        redis1 = get_redis()

        # When:
        redis1._reset_for_tests()
        redis2 = get_redis()

        # Then:
        assert redis1 != redis2

        # Clean up by resetting the instance.
        redis2._reset_for_tests()
