"""Unit tests for the Kyma A2A agent router.

Covers:
- _build_human_content() helper
- KymaAgentExecutor.execute() happy path and error paths
- KymaAgentExecutor.cancel()
- build_kyma_a2a_app() factory
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from a2a.server.agent_execution import RequestContext
from a2a.server.events import EventQueueLegacy
from a2a.types.a2a_pb2 import Message, Part, Role
from a2a.utils.errors import InternalError, InvalidParamsError, UnsupportedOperationError
from google.protobuf import json_format
from starlette.applications import Starlette
from starlette.testclient import TestClient

from agents.kyma.react_agent import UINavigationContext
from routers.kyma_agent_a2a import KymaAgentExecutor, _build_human_content, _get_cluster_id, build_kyma_a2a_app
from services.k8s import K8sAuthHeaders

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fake_k8s_client() -> MagicMock:
    """Return a mocked K8sClient whose API server URL is parseable, as a real client's would be."""
    client = MagicMock()
    client.get_api_server.return_value = "https://api.c-1234.kyma.example.com"
    return client


def _make_request_context(
    text: str = "list all namespaces",
    metadata: dict | None = None,
) -> RequestContext:
    """Build a minimal mock RequestContext."""
    message = Message(
        role=Role.ROLE_USER,
        parts=[Part(text=text)],
        message_id="msg-1",
        context_id="ctx-1",
        task_id="task-1",
    )
    ctx = MagicMock(spec=RequestContext)
    ctx.message = message
    ctx.get_user_input.return_value = text
    ctx.metadata = metadata or {}
    return ctx


# ---------------------------------------------------------------------------
# _build_human_content
# ---------------------------------------------------------------------------


class TestBuildHumanContent:
    """Tests for _build_human_content helper."""

    def test_prepends_context_when_resource_kind_set(self):
        """UI context with resource_kind should be prepended to query."""
        query = "why is it failing?"
        ui_context = UINavigationContext(
            resource_kind="Function",
            resource_name="my-fn",
            resource_api_version="serverless.kyma-project.io/v1alpha2",
            namespace="default",
        )
        result = _build_human_content(query, ui_context)
        assert "Resource kind: Function" in result
        assert query in result
        assert result.index("Resource kind") < result.index(query)

    def test_returns_bare_query_when_context_empty(self):
        """Empty UI context (no resource kind) should not prepend anything."""
        query = "list all namespaces"
        ui_context = UINavigationContext(resource_kind="")
        result = _build_human_content(query, ui_context)
        assert result == query


# ---------------------------------------------------------------------------
# KymaAgentExecutor.execute
# ---------------------------------------------------------------------------


class TestKymaAgentExecutorExecute:
    """Tests for KymaAgentExecutor.execute()."""

    @pytest.fixture()
    def executor(self):
        """Return a bare KymaAgentExecutor instance."""
        return KymaAgentExecutor()

    @pytest.fixture()
    def event_queue(self):
        """Return an in-memory event queue."""
        return EventQueueLegacy()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url, domains, expected_message",
        [
            ("http://api.example.com", ["example.com"], "https scheme"),
            ("https://attacker.invalid", ["example.com"], "not allowed"),
            ("https://api.example.com", [], "not allowed"),
            ("https://deceptiveexample.com", ["example.com"], "not allowed"),
            ("https://api.example.com.", ["example.com"], "not allowed"),
            ("https://api.example.com/?", ["example.com"], "not allowed"),
            ("https://[::1%25lo0.example.com]", ["example.com"], "not allowed"),
            ("https://10.0.0.8", ["0.0.8"], "not allowed"),
            ("https://evil.com\uff3bx.example.com", ["example.com"], "not allowed"),
        ],
    )
    async def test_decrypted_destination_rejected_before_cluster_side_effects(
        self, executor, event_queue, url, domains, expected_message, monkeypatch
    ):
        """Real decrypt/model and constructor boundaries reject caller URLs without cluster IO."""
        monkeypatch.setattr("services.k8s.ALLOWED_K8S_DOMAINS", domains)
        ctx = _make_request_context(
            metadata={
                "x-session-id": "synthetic-session",
                "x-encrypted-key": "synthetic-key",
                "x-client-iv": "synthetic-iv",
                "x-target-cluster-encrypted": "synthetic-envelope",
            }
        )
        payload = json.dumps(
            {
                "x-cluster-url": url,
                "x-cluster-certificate-authority-data": "c3ludGhldGlj",
                "x-k8s-authorization": "synthetic-token",
                "allowed_domains": ["attacker.invalid", "deceptiveexample.com", "example.com"],
                "ALLOWED_K8S_DOMAINS": ["attacker.invalid"],
            }
        )
        with (
            patch("routers.kyma_agent_a2a.init_config"),
            patch("routers.kyma_agent_a2a.Redis"),
            patch("routers.kyma_agent_a2a.EncryptionCache"),
            patch("routers.common.KeyStore"),
            patch("routers.common.Encryption") as encryption,
            patch("routers.kyma_agent_a2a.DataSanitizer"),
            patch("services.k8s.tempfile.NamedTemporaryFile") as files,
            patch("services.k8s.ssl.create_default_context") as tls,
            patch("services.k8s.client.api_client.ApiClient") as transport,
            patch("services.k8s.aiohttp.ClientSession") as session,
            patch("routers.kyma_agent_a2a.KymaReActAgent") as agent,
            patch("routers.kyma_agent_a2a.load_conversation_history", new_callable=AsyncMock) as history,
        ):
            encryption.return_value.decrypt = AsyncMock(return_value=payload)
            with pytest.raises(InvalidParamsError) as error:
                await executor.execute(ctx, event_queue)
            # Same client-error mapping as the REST path (422); the cause proves it was a policy rejection.
            assert isinstance(error.value.__cause__, ValueError)
            assert expected_message in str(error.value.__cause__)
            assert expected_message in str(error.value)
            for side_effect in (files, tls, transport, session, agent, history):
                side_effect.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url, domains",
        [
            ("https://api.example.com", ["example.com"]),
            ("HTTPS://API.EXAMPLE.COM", ["example.com"]),
            ("https://api.example.com.", ["example.com."]),
            # A single-label host has no second DNS label for the cluster id and must not raise IndexError.
            ("https://localhost", ["localhost"]),
        ],
    )
    async def test_decrypted_allowed_destination_reaches_agent(
        self, executor, event_queue, url, domains, monkeypatch, tmp_path
    ):
        """An allowed URL passes the real K8sClient policy and reaches the (mocked) agent without network access."""
        monkeypatch.setattr("services.k8s.ALLOWED_K8S_DOMAINS", domains)
        ctx = _make_request_context(
            metadata={
                "x-session-id": "synthetic-session",
                "x-encrypted-key": "synthetic-key",
                "x-client-iv": "synthetic-iv",
                "x-target-cluster-encrypted": "synthetic-envelope",
            }
        )
        payload = json.dumps(
            {
                "x-cluster-url": url,
                "x-cluster-certificate-authority-data": "c3ludGhldGlj",
                "x-k8s-authorization": "synthetic-token",
            }
        )
        with (
            patch("routers.kyma_agent_a2a.init_config") as config,
            patch("routers.kyma_agent_a2a.Redis"),
            patch("routers.kyma_agent_a2a.EncryptionCache"),
            patch("routers.common.KeyStore"),
            patch("routers.common.Encryption") as encryption,
            patch("routers.kyma_agent_a2a.DataSanitizer"),
            patch("services.k8s.tempfile.NamedTemporaryFile") as files,
            patch("services.k8s.ssl.create_default_context", return_value=None),
            patch("routers.kyma_agent_a2a._ModelsRegistry") as models,
            patch("routers.kyma_agent_a2a._SearchToolRegistry") as search_registry,
            patch("routers.kyma_agent_a2a.KymaReActAgent") as agent_cls,
            patch("routers.kyma_agent_a2a.load_conversation_history", new_callable=AsyncMock) as history,
            patch("routers.kyma_agent_a2a.save_conversation_history", new_callable=AsyncMock),
        ):
            files.return_value.__enter__.return_value.name = str(tmp_path / "synthetic-ca.pem")
            config.return_value = MagicMock(sanitization_config=None)
            encryption.return_value.decrypt = AsyncMock(return_value=payload)
            models.return_value = MagicMock(models={})
            search_registry.return_value = MagicMock(tool=MagicMock())
            history.return_value = []
            agent_cls.return_value.ainvoke = AsyncMock(return_value="synthetic answer")

            await executor.execute(ctx, event_queue)

        agent_cls.assert_called_once()
        assert agent_cls.call_args.kwargs["k8s_client"].get_api_server() == url
        event = await event_queue.dequeue_event()
        assert isinstance(event, Message)
        assert event.parts[0].text == "synthetic answer"

    @pytest.mark.asyncio
    async def test_raises_invalid_params_when_message_is_none(self, executor, event_queue):
        """Execute should raise InvalidParamsError when message is None."""
        ctx = MagicMock(spec=RequestContext)
        ctx.message = None
        ctx.get_user_input.return_value = ""
        ctx.metadata = {}

        with pytest.raises(InvalidParamsError):
            await executor.execute(ctx, event_queue)

    @pytest.mark.asyncio
    async def test_raises_invalid_params_when_query_empty(self, executor, event_queue):
        """Execute should raise InvalidParamsError when query text is empty."""
        ctx = _make_request_context(text="")
        ctx.get_user_input.return_value = ""

        with pytest.raises(InvalidParamsError):
            await executor.execute(ctx, event_queue)

    @pytest.mark.asyncio
    async def test_happy_path_enqueues_message(self, executor, event_queue, monkeypatch):
        """Execute should enqueue a Message with the agent's answer."""
        monkeypatch.setattr("services.k8s.ALLOWED_K8S_DOMAINS", ["example.com"])
        auth_headers = K8sAuthHeaders(
            x_cluster_url="https://api.example.com",
            x_cluster_certificate_authority_data="Y2E=",
            x_k8s_authorization="Bearer test-token",
        )
        ctx = _make_request_context(
            text="list all namespaces",
            metadata={
                "x-session-id": "sess-123",
                "x-encrypted-key": "key",
                "x-client-iv": "iv",
                "x-target-cluster-encrypted": "enc",
                "namespace": "default",
                "resourceType": "Namespace",
                "resourceName": "",
                "groupVersion": "v1",
            },
        )
        expected_answer = "Here are the namespaces: default, kube-system"

        with (
            patch("routers.kyma_agent_a2a.init_config") as mock_config,
            patch("routers.kyma_agent_a2a.Redis") as mock_redis_cls,
            patch("routers.kyma_agent_a2a.EncryptionCache") as mock_enc_cls,
            patch(
                "routers.kyma_agent_a2a.get_k8s_auth_headers_from_encrypted_payload", new_callable=AsyncMock
            ) as mock_headers,
            patch("routers.kyma_agent_a2a.DataSanitizer") as mock_sanitizer_cls,
            patch("routers.kyma_agent_a2a.K8sClient") as mock_k8s_cls,
            patch("routers.kyma_agent_a2a._ModelsRegistry") as mock_models_cls,
            patch("routers.kyma_agent_a2a._SearchToolRegistry") as mock_search_registry_cls,
            patch("routers.kyma_agent_a2a.KymaReActAgent") as mock_agent_cls,
            patch("routers.kyma_agent_a2a.load_conversation_history", new_callable=AsyncMock) as mock_load,
            patch("routers.kyma_agent_a2a.save_conversation_history", new_callable=AsyncMock),
        ):
            mock_config.return_value = MagicMock(sanitization_config=None)
            mock_redis_cls.return_value = MagicMock()
            mock_enc_cls.return_value = MagicMock()
            mock_headers.return_value = auth_headers
            mock_sanitizer_cls.return_value = MagicMock()
            mock_k8s_cls.return_value = _fake_k8s_client()
            mock_models_cls.return_value = MagicMock(models={})
            mock_search_registry_cls.return_value = MagicMock(tool=MagicMock())
            mock_load.return_value = []

            mock_agent_instance = AsyncMock()
            mock_agent_instance.ainvoke = AsyncMock(return_value=expected_answer)
            mock_agent_cls.return_value = mock_agent_instance

            await executor.execute(ctx, event_queue)
            mock_k8s_cls.assert_called_once_with(
                k8s_auth_headers=auth_headers, data_sanitizer=mock_sanitizer_cls.return_value
            )

        event = await event_queue.dequeue_event()
        assert isinstance(event, Message)
        assert event.role == Role.ROLE_AGENT
        assert len(event.parts) == 1
        assert event.parts[0].text == expected_answer

        # The response must carry per-request metrics in its metadata, stored
        # natively as a nested object (no JSON-string double-encoding).
        metadata = json_format.MessageToDict(event.metadata)
        assert "x-metrics" in metadata
        metrics = metadata["x-metrics"]
        assert isinstance(metrics, dict)
        # Struct stores numbers as doubles, so integer counts round-trip as floats.
        assert {k: (int(v) if isinstance(v, float) else v) for k, v in metrics.items()} == {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "llm_call_count": 0,
            "tool_calls": [],
            "tool_call_count": 0,
            "tool_call_counts": {},
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("cluster_url", "validation_error"),
        [
            ("https://api.disallowed.com", "is not allowed"),
            ("http://api.example.com", "https scheme"),
        ],
    )
    async def test_rejects_invalid_cluster_url_before_client_creation(
        self, executor, event_queue, monkeypatch, cluster_url, validation_error
    ):
        """The executor validates decrypted credentials itself, before any client or agent is created.

        K8sClient is mocked here, so this proves the check does not depend on the client constructor.
        """
        monkeypatch.setattr("services.k8s.ALLOWED_K8S_DOMAINS", ["example.com"])
        auth_headers = K8sAuthHeaders(
            x_cluster_url=cluster_url,
            x_cluster_certificate_authority_data="Y2E=",
            x_k8s_authorization="Bearer test-token",
        )
        ctx = _make_request_context()

        with (
            patch("routers.kyma_agent_a2a.init_config"),
            patch("routers.kyma_agent_a2a.Redis"),
            patch("routers.kyma_agent_a2a.EncryptionCache"),
            patch(
                "routers.kyma_agent_a2a.get_k8s_auth_headers_from_encrypted_payload",
                new_callable=AsyncMock,
                return_value=auth_headers,
            ),
            patch("routers.kyma_agent_a2a.K8sClient") as mock_k8s_cls,
            patch("routers.kyma_agent_a2a.KymaReActAgent") as mock_agent_cls,
        ):
            with pytest.raises(InvalidParamsError) as exc_info:
                await executor.execute(ctx, event_queue)

            assert isinstance(exc_info.value.__cause__, ValueError)
            assert validation_error in str(exc_info.value.__cause__)
            mock_k8s_cls.assert_not_called()
            mock_agent_cls.assert_not_called()

    @pytest.mark.asyncio
    async def test_raises_internal_error_on_k8s_client_error(self, executor, event_queue):
        """Execute should raise InternalError when a K8sClientError occurs."""
        from utils.exceptions import K8sClientError

        ctx = _make_request_context(
            text="list pods",
            metadata={
                "x-session-id": "sess-1",
                "x-encrypted-key": "k",
                "x-client-iv": "iv",
                "x-target-cluster-encrypted": "enc",
            },
        )

        with (
            patch("routers.kyma_agent_a2a.init_config") as mock_config,
            patch("routers.kyma_agent_a2a.Redis"),
            patch("routers.kyma_agent_a2a.EncryptionCache"),
            patch(
                "routers.kyma_agent_a2a.get_k8s_auth_headers_from_encrypted_payload", new_callable=AsyncMock
            ) as mock_headers,
        ):
            mock_config.return_value = MagicMock(sanitization_config=None)
            mock_headers.side_effect = K8sClientError(
                message="cluster unreachable",
                status_code=503,
                uri="/api/v1/namespaces",
            )

            with pytest.raises(InternalError):
                await executor.execute(ctx, event_queue)

    @pytest.mark.asyncio
    async def test_raises_internal_error_on_unexpected_exception(self, executor, event_queue):
        """Execute should raise InternalError on any unexpected exception."""
        ctx = _make_request_context(text="list pods", metadata={"x-session-id": "sess-2"})

        with (
            patch("routers.kyma_agent_a2a.init_config", side_effect=RuntimeError("unexpected")),
            pytest.raises(InternalError),
        ):
            await executor.execute(ctx, event_queue)

    @pytest.mark.asyncio
    async def test_context_id_echoed_in_response(self, executor, event_queue):
        """Execute should echo the incoming context_id back in the response message."""
        ctx = _make_request_context(
            text="list pods",
            metadata={
                "x-session-id": "sess-123",
                "x-encrypted-key": "k",
                "x-client-iv": "iv",
                "x-target-cluster-encrypted": "enc",
            },
        )
        # ctx.message.context_id == "ctx-1" (set by _make_request_context)

        with (
            patch("routers.kyma_agent_a2a.init_config") as mock_config,
            patch("routers.kyma_agent_a2a.Redis"),
            patch("routers.kyma_agent_a2a.EncryptionCache"),
            patch(
                "routers.kyma_agent_a2a.get_k8s_auth_headers_from_encrypted_payload", new_callable=AsyncMock
            ) as mock_headers,
            patch("routers.kyma_agent_a2a.DataSanitizer"),
            patch("routers.kyma_agent_a2a.K8sClient", return_value=_fake_k8s_client()),
            patch("routers.kyma_agent_a2a._ModelsRegistry") as mock_models_cls,
            patch("routers.kyma_agent_a2a._SearchToolRegistry") as mock_search_registry_cls,
            patch("routers.kyma_agent_a2a.KymaReActAgent") as mock_agent_cls,
            patch("routers.kyma_agent_a2a.load_conversation_history", new_callable=AsyncMock) as mock_load,
            patch("routers.kyma_agent_a2a.save_conversation_history", new_callable=AsyncMock),
        ):
            mock_config.return_value = MagicMock(sanitization_config=None)
            mock_headers.return_value = MagicMock()
            mock_models_cls.return_value = MagicMock(models={})
            mock_search_registry_cls.return_value = MagicMock(tool=MagicMock())
            mock_load.return_value = []
            mock_agent_instance = AsyncMock()
            mock_agent_instance.ainvoke = AsyncMock(return_value="answer")
            mock_agent_cls.return_value = mock_agent_instance

            await executor.execute(ctx, event_queue)

        event = await event_queue.dequeue_event()
        assert isinstance(event, Message)
        assert event.context_id == "ctx-1"

    @pytest.mark.asyncio
    async def test_new_context_id_generated_and_echoed_when_missing(self, executor, event_queue):
        """Execute should generate and echo a new context_id when none is provided."""
        message = Message(
            role=Role.ROLE_USER,
            parts=[Part(text="list pods")],
            message_id="msg-1",
            context_id="",  # no context_id
            task_id="task-1",
        )
        ctx = MagicMock(spec=RequestContext)
        ctx.message = message
        ctx.get_user_input.return_value = "list pods"
        ctx.metadata = {"x-encrypted-key": "k", "x-client-iv": "iv", "x-target-cluster-encrypted": "enc"}

        with (
            patch("routers.kyma_agent_a2a.init_config") as mock_config,
            patch("routers.kyma_agent_a2a.Redis"),
            patch("routers.kyma_agent_a2a.EncryptionCache"),
            patch(
                "routers.kyma_agent_a2a.get_k8s_auth_headers_from_encrypted_payload", new_callable=AsyncMock
            ) as mock_headers,
            patch("routers.kyma_agent_a2a.DataSanitizer"),
            patch("routers.kyma_agent_a2a.K8sClient", return_value=_fake_k8s_client()),
            patch("routers.kyma_agent_a2a._ModelsRegistry") as mock_models_cls,
            patch("routers.kyma_agent_a2a._SearchToolRegistry") as mock_search_registry_cls,
            patch("routers.kyma_agent_a2a.KymaReActAgent") as mock_agent_cls,
            patch("routers.kyma_agent_a2a.load_conversation_history", new_callable=AsyncMock) as mock_load,
            patch("routers.kyma_agent_a2a.save_conversation_history", new_callable=AsyncMock),
            patch("routers.kyma_agent_a2a.create_session_id", return_value="generated-uuid") as mock_create_sid,
        ):
            mock_config.return_value = MagicMock(sanitization_config=None)
            mock_headers.return_value = MagicMock()
            mock_models_cls.return_value = MagicMock(models={})
            mock_search_registry_cls.return_value = MagicMock(tool=MagicMock())
            mock_load.return_value = []
            mock_agent_instance = AsyncMock()
            mock_agent_instance.ainvoke = AsyncMock(return_value="answer")
            mock_agent_cls.return_value = mock_agent_instance

            await executor.execute(ctx, event_queue)

            mock_create_sid.assert_called_once()

        event = await event_queue.dequeue_event()
        assert isinstance(event, Message)
        assert event.context_id == "generated-uuid"


# ---------------------------------------------------------------------------
# KymaAgentExecutor.cancel
# ---------------------------------------------------------------------------


class TestKymaAgentExecutorCancel:
    """Tests for KymaAgentExecutor.cancel()."""

    @pytest.mark.asyncio
    async def test_cancel_raises_unsupported_operation_error(self):
        """Cancel should raise UnsupportedOperationError since it is not supported."""
        executor = KymaAgentExecutor()
        ctx = MagicMock(spec=RequestContext)
        queue = EventQueueLegacy()

        with pytest.raises(UnsupportedOperationError):
            await executor.cancel(ctx, queue)


# ---------------------------------------------------------------------------
# build_kyma_a2a_app
# ---------------------------------------------------------------------------


class TestBuildKymaA2aApp:
    """Tests for build_kyma_a2a_app() factory."""

    def test_returns_starlette_application(self):
        """Factory should return a Starlette instance."""
        app = build_kyma_a2a_app()
        assert isinstance(app, Starlette)

    def test_has_agent_card_route(self):
        """The sub-app should expose the agent card well-known path."""
        app = build_kyma_a2a_app()
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/.well-known/agent-card.json")
        assert response.status_code == 200  # noqa: PLR2004
        data = response.json()
        assert data["name"] == "Kyma Companion Agent"
        assert "skills" in data

    def test_chat_route_exists(self):
        """The sub-app should have a POST /chat route."""
        app = build_kyma_a2a_app()
        routes = {r.path for r in app.routes}  # type: ignore[attr-defined]
        assert "/chat" in routes

    def test_agent_card_contains_expected_fields(self):
        """Agent card should contain name, version, capabilities."""
        app = build_kyma_a2a_app()
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/.well-known/agent-card.json")
        data = response.json()
        assert data.get("version") == "1.0.0"
        assert "capabilities" in data


@pytest.mark.parametrize(
    "api_server, expected",
    [
        ("https://api.c-1234.kyma.ondemand.com", "c-1234"),
        ("https://api.example.com:6443/prefix", "example"),
        ("https://example.com", "com"),
        ("https://10.0.0.8:6443", "0"),
        # Hosts with fewer than two labels must not raise IndexError.
        ("https://localhost", "localhost"),
        ("https://localhost:6443", "localhost"),
    ],
)
def test_get_cluster_id(api_server, expected):
    """The cluster id is the second host label, or the whole host when there is only one label."""
    assert _get_cluster_id(api_server) == expected
