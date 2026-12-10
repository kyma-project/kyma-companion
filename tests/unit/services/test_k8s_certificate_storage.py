"""Regression tests for Kubernetes certificate-file lifetime."""

import base64
import contextlib
import ssl
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from services.k8s import K8sAuthHeaders, K8sClient


def auth_headers(client_certificate=False):
    """Build authentication headers containing only synthetic certificate data."""
    return K8sAuthHeaders(
        x_cluster_url="https://api.example.com",
        x_cluster_certificate_authority_data=base64.b64encode(b"synthetic-ca").decode(),
        x_k8s_authorization=None if client_certificate else "synthetic-token",
        x_client_certificate_data=base64.b64encode(b"synthetic-client-cert").decode() if client_certificate else None,
        x_client_key_data=base64.b64encode(b"synthetic-client-key").decode() if client_certificate else None,
    )


def test_token_auth_creates_no_certificate_files():
    """CA trust is loaded directly into the context for bearer-token clients."""
    with (
        patch("services.k8s.ssl.create_default_context") as create_context,
        patch("services.k8s.tempfile.NamedTemporaryFile") as files,
    ):
        result = K8sClient(auth_headers())
    assert result.client_ssl_context is create_context.return_value
    create_context.assert_called_once_with(cadata="synthetic-ca")
    files.assert_not_called()


@pytest.mark.parametrize("load_fails", [False, True])
def test_client_key_files_deleted_after_loading_or_failure(tmp_path, load_fails):
    """Real auto-deleted files exist only while the SSL context loads the synthetic identity."""
    context = Mock()
    paths = []
    original_temporary_file = tempfile.NamedTemporaryFile

    def temporary_file(*args, **kwargs):
        return original_temporary_file(*args, dir=tmp_path, **kwargs)

    def load_cert_chain(certfile, keyfile):
        paths.extend([Path(certfile), Path(keyfile)])
        assert Path(certfile).read_bytes() == b"synthetic-client-cert"
        assert Path(keyfile).read_bytes() == b"synthetic-client-key"
        if load_fails:
            raise ssl.SSLError("synthetic invalid certificate")

    context.load_cert_chain.side_effect = load_cert_chain
    with (
        patch("services.k8s.ssl.create_default_context", return_value=context),
        patch("services.k8s.tempfile.NamedTemporaryFile", side_effect=temporary_file),
    ):
        if load_fails:
            with pytest.raises(ssl.SSLError):
                K8sClient(auth_headers(client_certificate=True))
        else:
            result = K8sClient(auth_headers(client_certificate=True))
            assert result.client_ssl_context is context
    assert paths
    assert all(not path.exists() for path in paths)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("client_certificate", [False, True])
def test_dynamic_transport_uses_loaded_context_without_file_paths(tmp_path, client_certificate):
    """Lazy Kubernetes discovery/resource transports reuse CA and client identity from the loaded context."""
    context = Mock()
    with (
        patch("services.k8s.ssl.create_default_context", return_value=context),
        patch("services.k8s.dynamic.DynamicClient") as dynamic_client,
        patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected network access")),
    ):
        result = K8sClient(auth_headers(client_certificate=client_certificate))
        assert result.dynamic_client is dynamic_client.return_value
        configuration = result.api_client.configuration
        pool = result.api_client.rest_client.pool_manager.connection_from_url("https://api.example.com")
        assert pool.conn_kw["ssl_context"] is context
        assert configuration.verify_ssl is True
        assert configuration.ssl_ca_cert is None
        assert configuration.cert_file is None
        assert configuration.key_file is None
        result.api_client.close()


def test_loaded_client_identity_survives_file_removal(tmp_path, monkeypatch):
    """An in-process TLS handshake proves client-certificate authentication works after deleting files."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api.example.com")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("api.example.com")]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    private_key = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    cert_path, key_path = tmp_path / "synthetic-server-cert", tmp_path / "synthetic-server-key"
    cert_path.write_bytes(pem)
    key_path.write_bytes(private_key)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert_path, key_path)
    server_context.load_verify_locations(cadata=pem.decode())
    server_context.verify_mode = ssl.CERT_REQUIRED
    cert_path.unlink()
    key_path.unlink()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    result = K8sClient(
        K8sAuthHeaders(
            x_cluster_url="https://api.example.com",
            x_cluster_certificate_authority_data=base64.b64encode(pem).decode(),
            x_client_certificate_data=base64.b64encode(pem).decode(),
            x_client_key_data=base64.b64encode(private_key).decode(),
        )
    )
    assert list(tmp_path.iterdir()) == []
    client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
    client = result.client_ssl_context.wrap_bio(client_in, client_out, server_hostname="api.example.com")
    server = server_context.wrap_bio(server_in, server_out, server_side=True)
    for _ in range(10):
        for endpoint, outgoing, incoming in [(client, client_out, server_in), (server, server_out, client_in)]:
            with contextlib.suppress(ssl.SSLWantReadError):
                endpoint.do_handshake()
            incoming.write(outgoing.read())
        if client.version() and server.version():
            break
    assert client.version() is not None
    assert server.version() is not None
    assert server.getpeercert()
