"""Tests for HANA connection transport security."""

from unittest.mock import patch

from hdbcli import dbapi
from utils.hana import create_hana_connection


def test_connection_requires_verified_tls():
    """Document indexing always requests encryption and certificate validation."""
    with patch("utils.hana.dbapi.connect") as connect:
        assert (
            create_hana_connection("hana.example.com", 30015, "synthetic-user", "synthetic-password")
            is connect.return_value
        )
    connect.assert_called_once_with(
        address="hana.example.com",
        port=30015,
        user="synthetic-user",
        password="synthetic-password",
        encrypt=True,
        sslValidateCertificate=True,
    )


def test_tls_failure_does_not_fall_back_to_plaintext():
    """Failed certificate validation does not trigger an unverified connection attempt."""
    with patch("utils.hana.dbapi.connect", side_effect=dbapi.Error(1, "synthetic TLS failure")) as connect:
        assert create_hana_connection("hana.example.com", 443, "synthetic-user", "synthetic-password") is None
    connect.assert_called_once()
    assert connect.call_args.kwargs["encrypt"] is True
    assert connect.call_args.kwargs["sslValidateCertificate"] is True
