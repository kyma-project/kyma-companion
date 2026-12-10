import ssl
from unittest.mock import patch

from services.redis import _get_redis_connection


def _connection_options(monkeypatch, ssl_enabled: bool) -> dict:
    monkeypatch.setattr("services.redis.REDIS_HOST", "redis.example.com")
    monkeypatch.setattr("services.redis.REDIS_SSL_ENABLED", ssl_enabled)
    with patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected network access")):
        connection = _get_redis_connection()
    return connection.connection_pool.connection_kwargs


def test_tls_keeps_verification_and_minimum_version(monkeypatch):
    """Enabling TLS must keep certificate and hostname verification and require TLS 1.3."""
    options = _connection_options(monkeypatch, ssl_enabled=True)
    assert options["ssl_cert_reqs"] == "required"
    assert options["ssl_check_hostname"] is True
    assert options["ssl_ca_certs"] == "/etc/secret/ca.crt"
    assert options["ssl_min_version"] == ssl.TLSVersion.TLSv1_3


def test_plaintext_does_not_configure_tls(monkeypatch):
    """With TLS disabled the client must not carry TLS-only options."""
    options = _connection_options(monkeypatch, ssl_enabled=False)
    assert "ssl_ca_certs" not in options or options["ssl_ca_certs"] is None
    assert "ssl_min_version" not in options or options["ssl_min_version"] is None
