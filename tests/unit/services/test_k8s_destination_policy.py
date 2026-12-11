"""Regression tests for the shared Kubernetes destination boundary and redirects."""

from unittest.mock import patch

import pytest
from aioresponses import aioresponses
from kubernetes.client.exceptions import ApiException
from urllib3 import HTTPResponse

from services.k8s import MAX_LOGGED_URL_LENGTH, TRUNCATED_MARKER, K8sAuthHeaders, K8sClient, _loggable_url
from utils.exceptions import K8sClientError


@pytest.fixture(autouse=True)
def configured_domains(monkeypatch):
    """Use only synthetic, server-configured destinations."""
    monkeypatch.setattr("services.k8s.ALLOWED_K8S_DOMAINS", ["example.com"])
    with patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS/network access")):
        yield


@pytest.fixture
def certificate_io(tmp_path):
    """Mock certificate files and TLS parsing; no real credentials or files."""
    with (
        patch("services.k8s.tempfile.NamedTemporaryFile") as files,
        patch("services.k8s.ssl.create_default_context", return_value=None) as tls,
    ):
        files.return_value.__enter__.return_value.name = str(tmp_path / "synthetic-ca.pem")
        yield files, tls


def auth_headers(url="https://api.example.com", **extra):
    """Build caller-controlled headers with synthetic base64 CA data and token."""
    return K8sAuthHeaders.model_validate(
        {
            "x-cluster-url": url,
            "x-cluster-certificate-authority-data": "c3ludGhldGlj",
            "x-k8s-authorization": "synthetic-token",
            **extra,
        }
    )


@pytest.mark.parametrize("factory", [K8sClient, K8sClient.new])
@pytest.mark.parametrize(
    "url, domains",
    [
        ("http://api.example.com", ["example.com"]),
        ("https://untrusted.invalid", ["example.com"]),
        ("https://api.example.com", []),
        ("https://api.example.com", [" "]),
        ("https://api.example.com", ["example.com", " "]),
        ("https://api.example.com.", ["example.com"]),
        ("https://api.example.com.", [" "]),
        ("https://deceptiveexample.com", ["example.com"]),
        ("https://example.com.attacker.invalid", ["example.com"]),
        ("https://attacker.invalid@api.example.com", ["example.com"]),
        ("https://api.example.com@attacker.invalid", ["example.com"]),
        ("https://api.example.com\\attacker.example.com", ["example.com"]),
        ("https://api.exa\nmple.com", ["example.com"]),
        (" https://api.example.com", ["example.com"]),
        ("https://api.example.com?url=https://attacker.invalid", ["example.com"]),
        ("https://api.example.com#fragment", ["example.com"]),
        ("https://api.example.com:invalid", ["example.com"]),
        ("https://api.example.com:65536", ["example.com"]),
        ("https://api.example.com:0", ["example.com"]),
        ("https://api.example.com/?", ["example.com"]),
        ("https://api.example.com/#", ["example.com"]),
        ("https://api.example.com?", ["example.com"]),
        # IPv6 zone ids are interpreted by the resolver but look like a domain suffix to urllib.
        ("https://[::1%25lo0.example.com]", ["example.com"]),
        ("https://[::1%25lo0.example.com]:6443/", ["example.com"]),
        ("https://[fe80::1%25eth0.example.com]", ["example.com"]),
        ("https://[fd00:ec2::254%25x.example.com]", ["example.com"]),
        ("https://[::1%lo0.example.com]", ["example.com"]),
        # IP literals never use domain-suffix matching.
        ("https://10.0.0.8", ["0.0.8"]),
        ("https://10.0.0.8", ["0.8"]),
        ("https://[fd00::8]", ["::8"]),
        ("https://10.0.0.9", ["10.0.0.8"]),
        # Non-ASCII input can be parsed differently by urllib and yarl.
        ("https://evil.com\uff3bx.example.com", ["example.com"]),
        ("https://api\uff0eexample.com", ["example.com"]),
        ("https://api.example.com\uff0fpath", ["example.com"]),
        ("https://api.ex\u0430mple.com", ["example.com"]),
    ],
)
def test_construction_rejects_before_side_effects(factory, url, domains, monkeypatch, certificate_io):
    """Direct construction and the factory reject before decoding, IO or transport creation."""
    monkeypatch.setattr("services.k8s.ALLOWED_K8S_DOMAINS", domains)
    files, tls = certificate_io
    with (
        patch.object(K8sAuthHeaders, "get_decoded_certificate_authority_data") as decode,
        patch("services.k8s.client.api_client.ApiClient") as api_client,
        patch("services.k8s.aiohttp.ClientSession") as session,
        patch("services.k8s.dynamic.DynamicClient") as dynamic_client,
        pytest.raises(ValueError),
    ):
        factory(auth_headers(url))
    for side_effect in (files, tls, decode, api_client, session, dynamic_client):
        side_effect.assert_not_called()


@pytest.mark.parametrize("field", ["allowed_domains", "ALLOWED_K8S_DOMAINS", "get_allowed_k8s_domains"])
def test_client_fields_cannot_override_server_policy(field, certificate_io):
    """Unknown decrypted fields cannot authorize a destination at construction."""
    headers = auth_headers("https://attacker.invalid", **{field: ["attacker.invalid"]})
    with pytest.raises(ValueError, match="is not allowed"):
        K8sClient(headers)
    certificate_io[0].assert_not_called()


@pytest.mark.parametrize(
    "url, domains",
    [
        ("https://example.com", ["example.com"]),
        ("https://api.example.com:6443/prefix", [" EXAMPLE.COM "]),
        ("https://10.0.0.8:6443", ["10.0.0.8"]),
        ("https://[fd00::8]:6443", ["fd00::8"]),
        ("https://[FD00:0::8]:6443", ["fd00::8"]),
        ("HTTPS://API.EXAMPLE.COM", ["example.com"]),
        ("https://api.example.com.", ["example.com."]),
    ],
)
def test_allowed_destinations_construct_and_snapshot_headers(url, domains, monkeypatch, certificate_io):
    """Allowed HTTPS hosts, ports and private endpoints remain usable and cannot be mutated by callers."""
    monkeypatch.setattr("services.k8s.ALLOWED_K8S_DOMAINS", domains)
    headers = auth_headers(url)
    k8s_client = K8sClient(headers)
    headers.x_cluster_url = "http://attacker.invalid"
    assert k8s_client.get_api_server() == url
    certificate_io[1].assert_called_once()


def test_rejection_message_quotes_and_truncates_client_url(certificate_io):
    """A rejected URL is echoed repr-quoted and length-limited, so it cannot inject log lines."""
    url = "https://attacker.invalid/\nFORGED LOG LINE" + "a" * 1000
    with pytest.raises(ValueError, match="is not allowed") as error:
        K8sClient(auth_headers(url))
    message = str(error.value)
    assert "\n" not in message
    assert "\\n" in message
    assert len(message) < 2 * MAX_LOGGED_URL_LENGTH
    assert TRUNCATED_MARKER in message


@pytest.mark.parametrize("length, truncated", [(MAX_LOGGED_URL_LENGTH, False), (MAX_LOGGED_URL_LENGTH + 1, True)])
def test_truncation_marker_only_when_url_is_cut(length, truncated):
    """A URL of exactly the limit is not marked; one character more is."""
    url = "https://attacker.invalid/" + "a" * (length - len("https://attacker.invalid/"))
    assert len(url) == length
    assert _loggable_url(url).endswith(TRUNCATED_MARKER) is truncated


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["query", "logs"])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("location", ["http://api.example.com/escape", "https://attacker.invalid/escape"])
async def test_aiohttp_does_not_follow_redirects(path, status, location, certificate_io):
    """Both real aiohttp request paths report 3xx without contacting Location."""
    k8s_client = K8sClient(auth_headers())
    if path == "query":
        url = "https://api.example.com/api/v1/pods?limit=40"
    else:
        url = "https://api.example.com/api/v1/namespaces/default/pods/pod/log?container=container&tailLines=10"
    with aioresponses() as responses:
        responses.get(url, status=status, headers={"Location": location}, body="synthetic redirect")
        responses.get(location, payload={"escaped": True})
        with pytest.raises(K8sClientError) as error:
            if path == "query":
                await k8s_client.execute_get_api_request("api/v1/pods")
            else:
                await k8s_client._fetch_pod_logs_no_retry("pod", "default", "container", False, 10)
        assert error.value.status_code == status
        assert sum(len(calls) for calls in responses.requests.values()) == 1


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("location", ["http://api.example.com/escape", "https://attacker.invalid/escape"])
@pytest.mark.parametrize("path", ["/version", "/api/v1/pods"])
def test_dynamic_client_does_not_follow_redirects(status, location, path, certificate_io):
    """Exercise Kubernetes and urllib3 redirect handling with a mocked connection pool."""
    k8s_client = K8sClient(auth_headers())
    if path != "/version":
        # Skip discovery to exercise resource requests on the same real ApiClient.
        with patch("kubernetes.dynamic.client.LazyDiscoverer"):
            _ = k8s_client.dynamic_client

    def response(*args, **kwargs):
        # _make_request normally attaches the pool's retry policy to the response.
        return HTTPResponse(status=status, headers={"Location": location}, body=b"redirect", retries=kwargs["retries"])

    with patch("urllib3.connectionpool.HTTPConnectionPool._make_request", side_effect=response) as request:
        with pytest.raises(ApiException) as error:
            if path == "/version":
                _ = k8s_client.dynamic_client
            else:
                k8s_client.dynamic_client.request("get", path)
        assert error.value.status == status
        request.assert_called_once()
        assert request.call_args.args[2] == path


@pytest.mark.asyncio
async def test_allowed_https_request_still_works(certificate_io):
    """A valid cluster can still return resources through the real request path."""
    k8s_client = K8sClient(auth_headers())
    with aioresponses() as responses:
        responses.get("https://api.example.com/api/v1/pods?limit=40", payload={"kind": "Pod"})
        assert await k8s_client.execute_get_api_request("api/v1/pods") == {"kind": "Pod"}
