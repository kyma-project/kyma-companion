"""Regression tests for public error messages and persistent request logs."""

import json
import logging
from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from a2a.types.a2a_pb2 import Message, Part, Role
from a2a.utils.errors import InternalError
from fastapi import HTTPException, Response
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from kubernetes.client.exceptions import ApiException
from starlette.requests import Request

from agents.kyma.react_agent import _make_bound_tools
from main import handle_http_exception, logging_middleware
from rag.query_generator import QueryGenerator
from rag.reranker.reranker import LLMReranker
from routers import k8s_tools_api, kyma_tools_api
from routers.common import (
    K8sOverviewRequest,
    K8sQueryRequest,
    KymaQueryRequest,
    KymaResourceVersionRequest,
    PodLogsRequest,
)
from routers.kyma_agent_a2a import KymaAgentExecutor
from services.k8s import IK8sClient, K8sClient
from utils.exceptions import K8sClientError, public_error_message

_SENSITIVE = "synthetic-password=private-secret"
_RESOURCE = "synthetic-private-resource"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
def test_kubernetes_errors_keep_status_without_backend_details(status):
    error = K8sClientError(message=_SENSITIVE, status_code=status, uri=_RESOURCE, tool_name="query")
    expected = f"Kubernetes API request failed (HTTP {status}: {HTTPStatus(status).phrase})."
    assert public_error_message(error) == expected
    assert str(error) == repr(error) == expected
    http_error = HTTPException(status_code=status, detail={"message": _SENSITIVE, "uri": _RESOURCE})
    http_error.__cause__ = error
    response = handle_http_exception(http_error)
    assert response.status_code == status
    assert json.loads(response.body) == {"detail": expected}


def test_unwrapped_kubernetes_and_unknown_errors_are_safe():
    error = ApiException(status=403, reason=_SENSITIVE)
    error.body = _SENSITIVE
    assert public_error_message(error) == "Kubernetes API request failed (HTTP 403: Forbidden)."
    assert public_error_message(ValueError(_SENSITIVE)) == "The operation failed. Please try again later."


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["k8s-query", "kyma-query", "overview", "logs", "resource-version"])
async def test_rest_errors_and_logs_exclude_backend_text_and_identifiers(endpoint, caplog):
    error = K8sClientError(message=_SENSITIVE, status_code=403, uri=_RESOURCE)
    client = MagicMock(spec=IK8sClient)
    with caplog.at_level(logging.INFO), pytest.raises(HTTPException) as reported:
        if endpoint == "k8s-query":
            with patch.object(k8s_tools_api, "k8s_query_tool", SimpleNamespace(ainvoke=AsyncMock(side_effect=error))):
                await k8s_tools_api.query_k8s_resource(K8sQueryRequest(uri=_RESOURCE), client)
        elif endpoint == "kyma-query":
            with patch.object(kyma_tools_api, "kyma_query_tool", SimpleNamespace(ainvoke=AsyncMock(side_effect=error))):
                await kyma_tools_api.query_kyma_resource(KymaQueryRequest(uri=_RESOURCE), client)
        elif endpoint == "overview":
            with patch.object(
                k8s_tools_api, "k8s_overview_query_tool", SimpleNamespace(ainvoke=AsyncMock(side_effect=error))
            ):
                await k8s_tools_api.get_k8s_overview(
                    K8sOverviewRequest(namespace=_RESOURCE, resource_kind=_RESOURCE), client
                )
        elif endpoint == "logs":
            with patch.object(
                k8s_tools_api, "fetch_pod_logs_tool", SimpleNamespace(ainvoke=AsyncMock(side_effect=error))
            ):
                await k8s_tools_api.get_pod_logs(
                    PodLogsRequest(name=_RESOURCE, namespace=_RESOURCE), client, Response()
                )
        else:
            with patch.object(
                kyma_tools_api, "fetch_kyma_resource_version", MagicMock(invoke=MagicMock(side_effect=error))
            ):
                await kyma_tools_api.get_resource_version(KymaResourceVersionRequest(resource_kind=_RESOURCE), client)
    assert reported.value.status_code == HTTPStatus.FORBIDDEN
    assert _SENSITIVE not in str(reported.value.detail)
    assert _RESOURCE not in str(reported.value.detail)
    assert "403" in str(reported.value.detail)
    assert _SENSITIVE not in caplog.text
    assert _RESOURCE not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.asyncio
async def test_documentation_search_logs_exclude_query(caplog):
    tool = MagicMock()
    tool.arun_list = AsyncMock(return_value=["safe document"])
    from routers.common import SearchKymaDocRequest

    with caplog.at_level(logging.INFO):
        result = await kyma_tools_api.search_kyma_documentation(SearchKymaDocRequest(query=_SENSITIVE), tool)
    assert result.results == ["safe document"]
    assert _SENSITIVE not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("route_path", ["/api/resources/{resource_id}", None])
async def test_access_logs_use_route_template_without_raw_identifiers(route_path, caplog):
    scope = {
        "type": "http",
        "method": "GET",
        "scheme": "https",
        "path": "/api/resources/" + _RESOURCE,
        "headers": [],
        "query_string": _SENSITIVE.encode(),
    }
    if route_path:
        scope["route"] = SimpleNamespace(path=route_path)
    with caplog.at_level(logging.INFO):
        await logging_middleware(Request(scope), AsyncMock(return_value=Response(status_code=200)))
    assert _RESOURCE not in caplog.text
    assert _SENSITIVE not in caplog.text
    assert (route_path or "<unmatched>") in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name", ["kyma_query_tool", "fetch_kyma_resource_version", "k8s_overview_tool", "fetch_pod_logs_tool"]
)
async def test_react_tool_error_messages_exclude_backend_text(tool_name):
    client = MagicMock(spec=IK8sClient)
    error = K8sClientError(message=_SENSITIVE, status_code=404, uri=_RESOURCE)
    client.execute_get_api_request = AsyncMock(side_effect=error)
    client.get_resource_version.side_effect = error
    client.fetch_pod_logs = AsyncMock(side_effect=error)
    tools = _make_bound_tools(client, MagicMock(), {})
    tool = next(tool for tool in tools if tool.name == tool_name)
    with patch("agents.kyma.react_agent.get_relevant_context_from_k8s_cluster", AsyncMock(side_effect=error)):
        if tool_name == "kyma_query_tool":
            result = await tool.ainvoke({"uri": _RESOURCE})
        elif tool_name == "fetch_kyma_resource_version":
            result = await tool.ainvoke({"resource_kind": _RESOURCE})
        elif tool_name == "k8s_overview_tool":
            result = await tool.ainvoke({"namespace": _RESOURCE, "resource_kind": _RESOURCE})
        else:
            result = await tool.ainvoke({"name": _RESOURCE, "namespace": _RESOURCE, "container_name": _RESOURCE})
    assert _SENSITIVE not in result
    assert _RESOURCE not in result
    assert "404" in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        HTTPException(status_code=400, detail=_SENSITIVE),
        K8sClientError(_SENSITIVE, 403, _RESOURCE),
        ValueError(_SENSITIVE),
        InternalError(message=_SENSITIVE),
    ],
)
async def test_a2a_errors_and_logs_do_not_reflect_backend_text(error, caplog):
    context = MagicMock()
    context.message = Message(role=Role.ROLE_USER, parts=[Part(text="list pods")])
    context.get_user_input.return_value = "list pods"
    context.metadata = {}
    with (
        patch("routers.kyma_agent_a2a.init_config"),
        patch("routers.kyma_agent_a2a.Redis"),
        patch("routers.kyma_agent_a2a.EncryptionCache"),
        patch("routers.kyma_agent_a2a.get_k8s_auth_headers_from_encrypted_payload", AsyncMock(side_effect=error)),
        caplog.at_level(logging.INFO),
        pytest.raises(InternalError) as reported,
    ):
        await KymaAgentExecutor().execute(context, MagicMock())
    assert _SENSITIVE not in str(reported.value)
    assert _RESOURCE not in str(reported.value)
    assert _SENSITIVE not in caplog.text
    assert _RESOURCE not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_partial_log_failure_reason_is_safe():
    client = object.__new__(K8sClient)
    assert (
        client._get_error_reason(K8sClientError(_SENSITIVE, 503, _RESOURCE))
        == "Kubernetes API request failed (HTTP 503: Service Unavailable)."
    )
    assert _SENSITIVE not in client._get_error_reason(ValueError(_SENSITIVE))


@pytest.mark.parametrize("error_type", [RequestValidationError, ResponseValidationError])
def test_global_validation_errors_do_not_disclose_input_context_or_messages(error_type):
    error = error_type(
        errors=[
            {
                "type": "value_error",
                "loc": ("body", _RESOURCE),
                "msg": _SENSITIVE,
                "input": _SENSITIVE,
                "ctx": {"error": _SENSITIVE},
            }
        ]
    )
    response = handle_http_exception(error)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    body = response.body.decode()
    assert _SENSITIVE not in body
    assert _RESOURCE not in body
    assert "input" not in body
    assert "ctx" not in body


def test_real_kubernetes_exception_status_survives_tool_wrapping():
    error = ApiException(status=HTTPStatus.FORBIDDEN, reason=_SENSITIVE)
    wrapped = K8sClientError.from_exception(error, "query", _RESOURCE)
    assert wrapped.status_code == HTTPStatus.FORBIDDEN
    assert wrapped.public_message == "Kubernetes API request failed (HTTP 403: Forbidden)."


@pytest.mark.asyncio
async def test_query_generator_failure_logs_do_not_expose_original_query(caplog):
    generator = object.__new__(QueryGenerator)
    generator._chain = MagicMock()
    with (
        patch("rag.query_generator.ainvoke_chain", AsyncMock(side_effect=ValueError(_SENSITIVE))),
        caplog.at_level(logging.INFO),
    ):
        result = await generator.agenerate_queries(_SENSITIVE)
    assert result.queries == [_SENSITIVE]
    assert _SENSITIVE not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.asyncio
async def test_reranker_failure_logs_do_not_expose_queries(caplog):
    reranker = object.__new__(LLMReranker)
    reranker._chain_ainvoke = AsyncMock(side_effect=ValueError(_SENSITIVE))
    with (
        patch("rag.reranker.reranker.get_relevant_documents", return_value=["safe document"]),
        caplog.at_level(logging.INFO),
    ):
        result = await reranker.arerank([["safe document"]], [_SENSITIVE], 1, 1)
    assert result == ["safe document"]
    assert _SENSITIVE not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
