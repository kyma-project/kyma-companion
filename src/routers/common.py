"""
Common models, constants, and dependencies shared across routers.
"""

import hashlib
import json
import secrets
from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from pydantic import BaseModel, Field

from agents.kyma.tools.search import SearchKymaDocTool
from services.data_sanitizer import DataSanitizer, IDataSanitizer
from services.encryption import Encryption
from services.encryption_cache import EncryptionCache, get_encryption_cache
from services.k8s import IK8sClient, K8sAuthHeaders, K8sClient
from services.k8s_models import PodLogs, PodLogsDiagnosticContext
from services.key_store import KeyStore
from services.redis import Redis
from utils.config import Config, get_config
from utils.logging import get_logger
from utils.models.factory import IModel, ModelFactory
from utils.settings import (
    KYMA_AGENT_CONVERSATION_INSTANCE_PREFIX,
    KYMA_AGENT_CONVERSATION_PREFIX,
    KYMA_AGENT_CONVERSATION_TTL,
)
from utils.singleton_meta import SingletonMeta

logger = get_logger(__name__)


# ============================================================================
# Constants
# ============================================================================

API_PREFIX = "/api"

# ============================================================================
# Health/Probe Models
# ============================================================================


class ReadinessModel(BaseModel):
    """Response body representing the state of the Liveness Probe"""

    is_redis_initialized: bool
    is_hana_initialized: bool
    are_models_initialized: bool
    is_key_store_initialized: bool


class HealthModel(BaseModel):
    """Response body representing the state of the Readiness Probe"""

    is_redis_healthy: bool
    is_hana_healthy: bool
    is_usage_tracker_healthy: bool
    is_key_store_healthy: bool
    llms: dict[str, bool]


# ============================================================================
# K8s Tools Models
# ============================================================================


class K8sQueryRequest(BaseModel):
    """Request model for K8s resource query."""

    uri: str = Field(
        ...,
        description="Kubernetes API URI path (e.g., '/api/v1/namespaces/default/pods')",
        examples=[
            "/api/v1/namespaces/default/pods",
            "/apis/apps/v1/namespaces/default/deployments",
        ],
    )


class K8sQueryResponse(BaseModel):
    """Response model for K8s resource query."""

    data: dict | list[dict] = Field(..., description="Query result data")


class PodLogsRequest(BaseModel):
    """Request model for fetching pod logs."""

    name: str = Field(..., description="Pod name")
    namespace: str = Field(..., description="Namespace name")
    container_name: str = Field(default="", description="Container name within the pod")
    tail_lines: int = Field(
        default=10,
        ge=1,
        le=1000,
        description="Number of lines from the end of the logs to show",
    )


class PodLogsResponse(BaseModel):
    """Response model for pod logs."""

    logs: PodLogs = Field(
        ...,
        description="Container logs with current_container and previously_terminated_container",
    )
    diagnostic_context: PodLogsDiagnosticContext | None = Field(
        default=None,
        description="Optional diagnostic information when current pod logs are unavailable",
    )
    pod_name: str = Field(..., description="Pod name")
    container_name: str = Field(..., description="Container name")


class K8sOverviewRequest(BaseModel):
    """Request model for K8s cluster/namespace overview."""

    namespace: str = Field(
        default="",
        description='Namespace name. Use empty string "" for cluster-level overview',
    )
    resource_kind: str = Field(
        default="cluster",
        description='Resource kind: "cluster" for cluster overview, "namespace" for namespace overview',
    )


class K8sOverviewResponse(BaseModel):
    """Response model for K8s overview."""

    context: str = Field(..., description="Contextual information in YAML format")


# ============================================================================
# Kyma Tools Models
# ============================================================================


class KymaQueryRequest(BaseModel):
    """Request model for Kyma resource query."""

    uri: str = Field(
        ...,
        description="Kubernetes API URI path for Kyma resources",
        examples=[
            "/apis/serverless.kyma-project.io/v1alpha2/namespaces/default/functions",
            "/apis/gateway.kyma-project.io/v2/namespaces/default/apirules",
            "/apis/eventing.kyma-project.io/v1alpha2/namespaces/default/subscriptions",
        ],
    )


class KymaQueryResponse(BaseModel):
    """Response model for Kyma resource query."""

    data: dict | list[dict] = Field(..., description="Query result data")


class KymaResourceVersionRequest(BaseModel):
    """Request model for fetching Kyma resource version."""

    resource_kind: str = Field(
        ...,
        description="Kyma resource kind (e.g., 'Function', 'APIRule', 'TracePipeline')",
        examples=[
            "Function",
            "APIRule",
            "ServiceInstance",
            "TracePipeline",
            "Subscription",
        ],
    )


class KymaResourceVersionResponse(BaseModel):
    """Response model for Kyma resource version."""

    resource_kind: str = Field(..., description="Resource kind")
    api_version: str = Field(..., description="API version (e.g., 'group/version')")
    deprecation_warning: str | None = Field(default=None, description="Deprecation warning if the version is outdated")


class SearchKymaDocRequest(BaseModel):
    """Request model for searching Kyma documentation."""

    query: str = Field(
        ...,
        description="Search query for Kyma documentation",
        examples=[
            "Help me get started with kyma",
            "What are Kyma components?",
            "How to troubleshoot Kyma Istio module?",
        ],
    )
    top_k: int = Field(
        default=5,
        description="Number of top documents to return",
        ge=1,
        le=50,
    )


class SearchKymaDocResponse(BaseModel):
    """Response model for Kyma documentation search."""

    results: list[str] = Field(..., description="List of retrieved documents")
    query: str = Field(..., description="Original search query")


# ============================================================================
# Cluster Region Models
# ============================================================================


class ClusterRegionResponse(BaseModel):
    """Response model for cluster region info."""

    shoot_id: str = Field(..., alias="shoot-id", description="Shoot cluster identifier")
    region: str = Field(..., description="Cloud provider region (e.g. us-east-1)")
    platform_region: str = Field(..., alias="platformRegion", description="SAP BTP platform region")
    provider: str = Field(..., description="Cloud provider (e.g. AWS, GCP, Azure)")
    is_eu_access_only: bool = Field(
        ..., alias="isEUAccessOnly", description="True if the cluster is EU-Access restricted"
    )

    model_config = {"populate_by_name": True}


# ============================================================================
# Shared Dependencies
# ============================================================================


def init_config() -> Config:
    """Initialize the config object."""
    return get_config()


def init_data_sanitizer(
    config: Annotated[Config, Depends(init_config)],
) -> IDataSanitizer:
    """Initialize the data sanitizer instance."""
    return DataSanitizer(config.sanitization_config)


class _ModelsRegistry(metaclass=SingletonMeta):
    """Singleton registry for the models dictionary."""

    def __init__(self, config: Config):
        try:
            model_factory = ModelFactory(config=config)
            self.models: dict[str, IModel | Embeddings] = model_factory.create_models()
        except Exception as e:
            logger.error("Model initialization failed (%s)", type(e).__name__)
            SingletonMeta.reset_instance(_ModelsRegistry)
            raise HTTPException(
                status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
                detail="Failed to initialize models",
            ) from e


class _SearchToolRegistry(metaclass=SingletonMeta):
    """Singleton registry for SearchKymaDocTool to avoid reinitializing RAGSystem on every request."""

    def __init__(self, models: dict[str, IModel | Embeddings]):
        try:
            self.tool = SearchKymaDocTool(models)
        except Exception as e:
            logger.error("Search tool initialization failed (%s)", type(e).__name__)
            SingletonMeta.reset_instance(_SearchToolRegistry)
            raise HTTPException(
                status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
                detail="Failed to initialize search tool",
            ) from e


def init_models_dict(
    config: Annotated[Config, Depends(init_config)],
) -> dict[str, IModel | Embeddings]:
    """
    Initialize models dictionary from config.

    Creates a dict of model_name -> model instance for use by tools
    that require LLM models and embeddings.
    Uses SingletonMeta to avoid recreating models on every request.
    """
    return _ModelsRegistry(config).models


def init_search_tool(
    models: Annotated[dict[str, IModel | Embeddings], Depends(init_models_dict)],
) -> SearchKymaDocTool:
    """
    Initialize SearchKymaDocTool singleton.

    Instantiates SearchKymaDocTool (and therefore RAGSystem) once and caches it.
    Uses SingletonMeta to avoid reinitializing RAGSystem on every request.
    """
    return _SearchToolRegistry(models).tool


async def init_k8s_client(
    data_sanitizer: Annotated[IDataSanitizer, Depends(init_data_sanitizer)],
    encryption_cache: Annotated[EncryptionCache, Depends(get_encryption_cache)],
    # Plain headers for backward compatibility.
    x_cluster_url: Annotated[str, Header()] = None,  # type: ignore[assignment]
    x_cluster_certificate_authority_data: Annotated[str, Header()] = None,  # type: ignore[assignment]
    x_k8s_authorization: Annotated[str, Header()] = None,  # type: ignore[assignment]
    x_client_certificate_data: Annotated[str, Header()] = None,  # type: ignore[assignment]
    x_client_key_data: Annotated[str, Header()] = None,  # type: ignore[assignment]
    # Encrypted headers for new authentication mechanism.
    x_encrypted_key: Annotated[str, Header()] = None,  # type: ignore[assignment]
    x_client_iv: Annotated[str, Header()] = None,  # type: ignore[assignment]
    x_session_id: Annotated[str, Header()] = None,  # type: ignore[assignment]
    x_target_cluster_encrypted: Annotated[str, Header()] = None,  # type: ignore[assignment]
) -> IK8sClient:
    """
    Initialize K8s client with authentication headers.

    Required headers:
    - x-cluster-url: Kubernetes cluster URL
    - x-cluster-certificate-authority-data: Base64 encoded CA certificate

    Authentication (one of):
    - x-k8s-authorization: Bearer token
    - x-client-certificate-data & x-client-key-data: Client certificates
    """
    k8s_auth_headers = K8sAuthHeaders(
        x_cluster_url=x_cluster_url if x_cluster_url else "",
        x_cluster_certificate_authority_data=x_cluster_certificate_authority_data
        if x_cluster_certificate_authority_data
        else "",
        x_k8s_authorization=x_k8s_authorization if x_k8s_authorization else None,
        x_client_certificate_data=x_client_certificate_data if x_client_certificate_data else None,
        x_client_key_data=x_client_key_data if x_client_key_data else None,
    )

    # if x_target_cluster_encrypted is provided, get the K8s auth headers from the encrypted payload
    if x_target_cluster_encrypted:
        k8s_auth_headers = await get_k8s_auth_headers_from_encrypted_payload(
            x_encrypted_key, x_client_iv, x_session_id, x_target_cluster_encrypted, encryption_cache
        )

    # validate the K8s auth headers
    try:
        k8s_auth_headers.validate_headers()
    except Exception as e:
        raise HTTPException(status_code=422, detail="Invalid Kubernetes authentication headers") from e

    # Note: K8sClient initialization doesn't immediately validate connection
    # Connection validation is deferred until first API call (lazy initialization)
    # This allows authentication errors to be caught by route handlers
    return K8sClient(
        k8s_auth_headers=k8s_auth_headers,
        data_sanitizer=data_sanitizer,
    )


async def get_k8s_auth_headers_from_encrypted_payload(
    x_encrypted_key: str,
    x_client_iv: str,
    x_session_id: str,
    x_target_cluster_encrypted: str,
    encryption_cache: EncryptionCache,
) -> K8sAuthHeaders:
    """
    Get K8s auth headers from encrypted payload.

    x_encrypted_key: base64(nonce ‖ AES-GCM ciphertext+tag) of the random AES-256 key,
                     encrypted with the ECDH-derived shared key.
    x_client_iv: base64-encoded 12-byte nonce used for payload encryption.
    x_session_id: session identifier used to resolve the client's ECDH public key.
    x_target_cluster_encrypted: base64(AES-GCM ciphertext+tag) of the JSON cluster payload,
                                encrypted with the random AES-256 key.
    """

    if not x_encrypted_key or not x_client_iv or not x_target_cluster_encrypted:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail="Missing required encrypted headers (x-encrypted-key, x-client-iv, x-target-cluster-encrypted)",
        )

    try:
        private_key = KeyStore().get_private_key()
        # decrypt the payload using the encryption service.
        encryption = Encryption(private_key, encryption_cache)
        payload = await encryption.decrypt(x_encrypted_key, x_client_iv, x_session_id, x_target_cluster_encrypted)
        # parse the payload as JSON and convert to a K8sAuthHeaders instance
        payload = json.loads(payload)
        # convert all keys to lowercase to match the K8sAuthHeaders model
        auth_headers = {k.lower(): v for k, v in payload.items()}
        return K8sAuthHeaders.model_validate(auth_headers)
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail="Invalid encrypted cluster authentication headers",
        ) from e
    except Exception as e:
        raise HTTPException(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            detail="Failed to decrypt cluster authentication headers",
        ) from e


# ============================================================================
# Conversation History Helpers
# ============================================================================

# Keep the existing list-valued history format so old and new pods interoperate during
# rolling deployment. This script atomically selects one stable instance ID and writes
# both keys. A stale metadata key is replaced when the history itself has expired.
_SAVE_CONVERSATION_SCRIPT = """
local history_exists = 0
local history_type = redis.call('TYPE', KEYS[1]).ok
if history_type == 'string' then
    local history = redis.call('GET', KEYS[1])
    local valid_json, decoded = pcall(cjson.decode, history)
    local valid_messages = valid_json and type(decoded) == 'table' and string.match(history, '^%s*%[')
    if valid_messages then
        for _, message in ipairs(decoded) do
            if type(message) ~= 'table' then
                valid_messages = false
                break
            end
        end
    end
    if valid_messages then
        history_exists = 1
    end
elseif history_type ~= 'none' then
    redis.call('DEL', KEYS[1])
end
local metadata_type = redis.call('TYPE', KEYS[2]).ok
if metadata_type ~= 'string' and metadata_type ~= 'none' then
    redis.call('DEL', KEYS[2])
end
local conversation_id = metadata_type == 'string' and redis.call('GET', KEYS[2]) or false
if conversation_id and (string.len(conversation_id) ~= 64 or string.match(conversation_id, '[^0-9a-f]')) then
    conversation_id = false
end
if history_exists == 0 then
    conversation_id = ARGV[3]
elseif not conversation_id then
    conversation_id = ARGV[4]
end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('SET', KEYS[2], conversation_id, 'EX', ARGV[2])
return conversation_id
"""


def _serialize_message(message: BaseMessage) -> dict:
    """Serialize a BaseMessage to a JSON-serializable dictionary."""
    if isinstance(message, HumanMessage):
        return {"type": "human", "content": message.content}
    elif isinstance(message, AIMessage):
        return {
            "type": "ai",
            "content": message.content,
            "tool_calls": getattr(message, "tool_calls", []),
            "name": getattr(message, "name", None),
        }
    else:
        return {"type": type(message).__name__, "content": str(message)}


def _deserialize_messages(messages_data: list[dict]) -> list[BaseMessage]:
    """Deserialize a list of message dictionaries back into BaseMessage instances."""
    messages: list[BaseMessage] = []
    for msg_data in messages_data:
        msg_type = msg_data.get("type")
        content = msg_data.get("content", "")

        if msg_type == "human":
            messages.append(HumanMessage(content=content))
        elif msg_type == "ai":
            ai_msg = AIMessage(content=content)
            if msg_data.get("tool_calls"):
                ai_msg.tool_calls = msg_data["tool_calls"]
            if msg_data.get("name"):
                ai_msg.name = msg_data["name"]
            messages.append(ai_msg)

    return messages


def _message_text(content: str | list | None) -> str:
    """Extract text from a serialized message using the same rules as segmentation."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block["text"]
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        )
    return ""


def _legacy_conversation_id(messages_data: list[dict]) -> str:
    """Preserve the former first-query fingerprint when metadata is first introduced."""
    first_query = next(
        (
            _message_text(message.get("content"))
            for message in messages_data
            if isinstance(message, dict) and message.get("type") == "human"
        ),
        "",
    )
    return hashlib.sha256(first_query.encode("utf-8")).hexdigest()


async def load_conversation_history(redis_conn: Redis, session_id: str) -> list[BaseMessage]:
    """Load conversation history from Redis for the given session_id.

    Returns an empty list if no history exists or Redis is unavailable.
    """
    if not redis_conn.has_connection():
        return []

    try:
        key = f"{KYMA_AGENT_CONVERSATION_PREFIX}{session_id}"
        raw = await redis_conn.get_connection().get(key)
        if raw is None:
            return []

        return _deserialize_messages(json.loads(raw))
    except Exception as e:
        logger.error("Conversation history load failed (%s)", type(e).__name__)
        return []


async def save_conversation_history(redis_conn: Redis, session_id: str, messages: list[BaseMessage]) -> None:
    """Save conversation history to Redis for the given session_id.

    Overwrites the previous history with the updated message list.
    """
    if not redis_conn.has_connection():
        return

    try:
        key = f"{KYMA_AGENT_CONVERSATION_PREFIX}{session_id}"
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        instance_key = f"{KYMA_AGENT_CONVERSATION_INSTANCE_PREFIX}{session_hash}"
        messages_data = [_serialize_message(msg) for msg in messages]
        conn = redis_conn.get_connection()
        await conn.eval(
            _SAVE_CONVERSATION_SCRIPT,
            2,
            key,
            instance_key,
            json.dumps(messages_data),
            KYMA_AGENT_CONVERSATION_TTL,
            secrets.token_hex(32),
            _legacy_conversation_id(messages_data),
        )
    except Exception as e:
        logger.error("Conversation history persistence failed (%s)", type(e).__name__)
