"""Regression tests for Kubernetes response byte and duration budgets."""

import asyncio
import gzip
import json
from http import HTTPStatus
from unittest.mock import Mock, patch

import pytest
from aioresponses import aioresponses

from services.k8s import K8sAuthHeaders, K8sClient, _read_bounded_response
from utils.exceptions import K8sClientError


@pytest.fixture
def k8s_client():
    """Use synthetic credentials and bypass certificate IO."""
    with patch("services.k8s.K8sClient.__init__", return_value=None):
        result = K8sClient(K8sAuthHeaders())
    result.k8s_auth_headers = K8sAuthHeaders(
        x_cluster_url="https://api.example.com", x_k8s_authorization="synthetic-token"
    )
    result.client_ssl_context = None
    result.data_sanitizer = None
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["query", "logs"])
@pytest.mark.parametrize("budget", [0, 1, 10])
async def test_oversized_success_body_is_rejected(k8s_client, monkeypatch, path, budget):
    """Neither resources nor logs can exceed or disable the configured byte cap."""
    monkeypatch.setattr("services.k8s.K8S_API_RESPONSE_MAX_BYTES", budget)
    url = (
        "https://api.example.com/api/v1/pods?limit=40"
        if path == "query"
        else "https://api.example.com/api/v1/namespaces/default/pods/pod/log?container=container&tailLines=10"
    )
    with aioresponses() as responses:
        responses.get(url, body="synthetic body exceeding the budget")
        with pytest.raises(K8sClientError) as error:
            if path == "query":
                await k8s_client.execute_get_api_request("api/v1/pods")
            else:
                await k8s_client._fetch_pod_logs_no_retry("pod", "default", "container", False, 10)
    assert error.value.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert "synthetic body" not in error.value.message


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["query", "logs"])
async def test_error_bodies_are_bounded(k8s_client, monkeypatch, path):
    """Upstream error text is rejected before oversized content can be parsed or reflected."""
    monkeypatch.setattr("services.k8s.K8S_API_ERROR_MAX_BYTES", 8)
    url = (
        "https://api.example.com/api/v1/pods?limit=40"
        if path == "query"
        else "https://api.example.com/api/v1/namespaces/default/pods/pod/log?container=container&tailLines=10"
    )
    with aioresponses() as responses:
        responses.get(url, status=503, body="synthetic error data exceeding the budget")
        with pytest.raises(K8sClientError) as error:
            if path == "query":
                await k8s_client.execute_get_api_request("api/v1/pods")
            else:
                await k8s_client._fetch_pod_logs_no_retry("pod", "default", "container", False, 10)
    assert error.value.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert "synthetic error data" not in error.value.message


@pytest.mark.asyncio
@pytest.mark.parametrize("exceeds", [False, True])
async def test_pagination_shares_one_byte_budget(k8s_client, monkeypatch, exceeds):
    """Each page consumes the same aggregate budget while allowed multi-page queries remain valid."""
    monkeypatch.setattr("services.k8s.K8S_API_PAGINATION_MAX_PAGE", 2)
    first = json.dumps({"items": [{"name": "first"}], "metadata": {"continue": "next"}})
    second = json.dumps({"items": [{"name": "second"}]})
    monkeypatch.setattr("services.k8s.K8S_API_RESPONSE_MAX_BYTES", len(first) + len(second) - int(exceeds))
    with aioresponses() as responses:
        responses.get("https://api.example.com/api/v1/pods?limit=40", body=first)
        responses.get("https://api.example.com/api/v1/pods?limit=40&continue=next", body=second)
        if exceeds:
            with pytest.raises(K8sClientError, match="byte limit"):
                await k8s_client.execute_get_api_request("api/v1/pods")
        else:
            assert await k8s_client.execute_get_api_request("api/v1/pods") == [{"name": "first"}, {"name": "second"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("budget, succeeds", [(2, False), (3, True)])
async def test_logs_count_utf8_bytes(k8s_client, monkeypatch, budget, succeeds):
    """A byte boundary accounts for multi-byte text while preserving normal line decoding."""
    monkeypatch.setattr("services.k8s.K8S_API_RESPONSE_MAX_BYTES", budget)
    with aioresponses() as responses:
        responses.get(
            "https://api.example.com/api/v1/namespaces/default/pods/pod/log?container=container&tailLines=10",
            body="é\n",
        )
        if succeeds:
            assert await k8s_client._fetch_pod_logs_no_retry("pod", "default", "container", False, 10) == ["é"]
        else:
            with pytest.raises(K8sClientError):
                await k8s_client._fetch_pod_logs_no_retry("pod", "default", "container", False, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["query", "logs"])
async def test_stream_deadline_cancels_the_operation(k8s_client, monkeypatch, path):
    """Slow response streams cannot hold a resource/log operation open indefinitely."""
    monkeypatch.setattr("services.k8s.K8S_API_REQUEST_TIMEOUT_SECONDS", 0.01)

    async def stalled_response(*args, **kwargs):
        await asyncio.sleep(1)
        return b"{}"

    url = (
        "https://api.example.com/api/v1/pods?limit=40"
        if path == "query"
        else "https://api.example.com/api/v1/namespaces/default/pods/pod/log?container=container&tailLines=10"
    )
    with aioresponses() as responses:
        responses.get(url, body="{}")
        with patch("services.k8s._read_bounded_response", side_effect=stalled_response), pytest.raises(TimeoutError):
            if path == "query":
                await k8s_client.execute_get_api_request("api/v1/pods")
            else:
                await k8s_client._fetch_pod_logs_no_retry("pod", "default", "container", False, 10)


@pytest.mark.asyncio
async def test_reader_stops_consuming_at_limit():
    """The streaming reader abandons later chunks immediately on overflow."""
    consumed = []

    async def chunks(size):
        for chunk in [b"1234", b"56", b"unread"]:
            consumed.append(chunk)
            yield chunk

    response = Mock()
    response.headers = {}
    response.content.iter_chunked = chunks
    with pytest.raises(K8sClientError):
        await _read_bounded_response(response, 5, "synthetic-uri")
    assert consumed == [b"1234", b"56"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["query", "logs"])
async def test_unexpected_compression_cannot_bypass_the_budget(k8s_client, monkeypatch, path):
    """Request identity encoding and reject compressed responses before a decompressor can expand them."""
    monkeypatch.setattr("services.k8s.K8S_API_RESPONSE_MAX_BYTES", 100)
    url = (
        "https://api.example.com/api/v1/pods?limit=40"
        if path == "query"
        else "https://api.example.com/api/v1/namespaces/default/pods/pod/log?container=container&tailLines=10"
    )
    with aioresponses() as responses:
        responses.get(url, body=gzip.compress(b"synthetic-content" * 1000), headers={"Content-Encoding": "gzip"})
        with pytest.raises(K8sClientError, match="unexpected compressed response"):
            if path == "query":
                await k8s_client.execute_get_api_request("api/v1/pods")
            else:
                await k8s_client._fetch_pod_logs_no_retry("pod", "default", "container", False, 10)
        request = next(iter(responses.requests.values()))[0]
        assert request.kwargs["headers"]["Accept-Encoding"] == "identity"


@pytest.mark.asyncio
async def test_logs_preserve_embedded_carriage_returns_and_unicode_separators(k8s_client):
    """Bounded buffering preserves the former newline-based log line semantics."""
    with aioresponses() as responses:
        responses.get(
            "https://api.example.com/api/v1/namespaces/default/pods/pod/log?container=container&tailLines=10",
            body="first\rprogress\nlast\u2028part\n",
        )
        assert await k8s_client._fetch_pod_logs_no_retry("pod", "default", "container", False, 10) == [
            "first\rprogress",
            "last\u2028part",
        ]
