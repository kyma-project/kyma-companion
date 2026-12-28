import json
import logging
import os
import sys
from enum import StrEnum
from pathlib import Path

from decouple import config, strtobool


class RetrievalMode(StrEnum):
    """Document retrieval strategy used by the RAG system."""

    RERANKER = "reranker"  # Query rewrite -> multi-query retrieval -> LLM reranking.
    VECTOR = "vector"  # Single embedding similarity search; no query rewrite, no reranking.
    FUSION = "fusion"  # Query rewrite -> multi-query retrieval -> Reciprocal Rank Fusion; no LLM reranking (default).


def _parse_bool(value: object) -> bool:
    """Parse a boolean setting, ignoring surrounding whitespace; an empty value means False.

    Raises ValueError for anything that is not a recognised boolean spelling.
    """
    text = str(value).strip()
    return False if text == "" else strtobool(text)


def load_env_from_json() -> Path:
    """Load the configuration from the config.json file. Returns the path to the config file used."""
    # if running tests with pytest, use config_test.json
    if "pytest" in sys.modules:
        test_config_path = Path(__file__).parent.parent.parent / "config" / "config.test.json"
        if test_config_path.exists():
            default_config_path = test_config_path
        else:
            default_config_path = Path(__file__).parent.parent.parent / "config" / "config.json"
            logging.warning(
                f"Test config file {test_config_path} not found. Using default config file {default_config_path}"
            )
    else:
        default_config_path = Path(__file__).parent.parent.parent / "config" / "config.json"

    config_path = Path(os.getenv("CONFIG_PATH", default_config_path))

    try:
        # Load the configuration from the given path and set the environment variables.
        with config_path.open() as file:
            config_file = json.load(file)

            # Set environment variables for all keys except "models"
            for key, value in config_file.items():
                if key == "models":  # Skip models
                    continue
                elif isinstance(value, list | dict):
                    os.environ[key] = json.dumps(value)
                else:
                    os.environ[key] = str(value)
        return config_path
    except json.JSONDecodeError:
        logging.exception(f"Invalid JSON format in config file {config_path}")
        raise
    except FileNotFoundError:
        logging.error(
            f"Config file not found at {config_path}. Place the config file at the default location:"
            f"{default_config_path} or set the CONFIG_PATH environment variable."
        )
        raise
    except Exception:
        logging.exception(f"Error loading config from {config_path}")
        raise


# Load the environment variables from the json file.
config_path = load_env_from_json()

# Read the configs.
# Logging configuration - can be set in config.json or via environment variables
# LOG_LEVEL: "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL" (default: INFO)
# LOG_FORMAT: "json" (structured, production), "pretty" (formatted JSON, dev), or "standard" (human-readable)
LOG_LEVEL = config("LOG_LEVEL", default="INFO")
LOG_FORMAT = config("LOG_FORMAT", default="json")

# Server configuration - host and port for uvicorn
HOST = config("HOST", default="0.0.0.0")
PORT = config("PORT", default=8000, cast=int)
KYMA_A2A_BASE_URL = config("KYMA_A2A_BASE_URL", default=f"https://{HOST}/api/agent/kyma")

# Initialization of the main chat LLM models and main embedding model.
MAIN_MODEL_NAME = config("MAIN_MODEL_NAME", default="gpt-4.1")
MAIN_MODEL_MINI_NAME = config("MAIN_MODEL_MINI_NAME", default="gpt-4o-mini")
MAIN_EMBEDDING_MODEL_NAME = config("MAIN_EMBEDDING_MODEL_NAME", default="text-embedding-3-large")
LLM_REQUEST_TIMEOUT_SECONDS = config("LLM_REQUEST_TIMEOUT_SECONDS", default=120, cast=int)

# Redis
# The service connects with the separate REDIS_* settings below; it does not read a REDIS_URL.
REDIS_HOST = config("REDIS_HOST", default="localhost")
REDIS_PORT = config("REDIS_PORT", default=6379, cast=int)
REDIS_USER = config("REDIS_USER", default="").strip()  # optional named ACL user; surrounding whitespace is ignored
REDIS_PASSWORD = config("REDIS_PASSWORD", default="")  # optional
REDIS_DB_NUMBER = config("REDIS_DB_NUMBER", default=0, cast=int)  # optional
# Parsed as a boolean after trimming surrounding whitespace. Accepted values (case-insensitive): enabled by
# "true", "t", "yes", "y", "on", "1"; disabled by "false", "f", "no", "n", "off", "0" or an empty value.
# Anything else raises ValueError at startup instead of silently enabling or disabling TLS.
REDIS_SSL_ENABLED = config("REDIS_SSL_ENABLED", default="false", cast=_parse_bool)
REDIS_TTL = config("REDIS_TTL", default=43200, cast=int)  # Default 12 Hours
KYMA_AGENT_CONVERSATION_TTL = config("KYMA_AGENT_CONVERSATION_TTL", default=604800, cast=int)  # Default 7 Days
KYMA_AGENT_CONVERSATION_PREFIX = config("KYMA_AGENT_CONVERSATION_PREFIX", default="kyma_agent_conversation:")
KYMA_AGENT_CONVERSATION_INSTANCE_PREFIX = config(
    "KYMA_AGENT_CONVERSATION_INSTANCE_PREFIX", default="kyma_agent_conversation_instance:"
)

# RAG
RAG_RELEVANCY_SCORE_THRESHOLD = config("RAG_RELEVANCY_SCORE_THRESHOLD", default=0.5, cast=float)
# Document retrieval strategy: "reranker" (default), "vector", or "fusion". Set before starting the agent.
RETRIEVAL_MODE = config("RETRIEVAL_MODE", default=RetrievalMode.RERANKER, cast=RetrievalMode)
# Number of documents returned per RAG search.
RAG_TOP_K = config("RAG_TOP_K", default=5, cast=int)
# Number of alternative queries the query generator rewrites per search (used by reranker and fusion modes).
RAG_NUM_QUERIES = config("RAG_NUM_QUERIES", default=4, cast=int)

assert RAG_TOP_K > 0, f"RAG_TOP_K must be positive, got {RAG_TOP_K}"
assert RAG_NUM_QUERIES > 0, f"RAG_NUM_QUERIES must be positive, got {RAG_NUM_QUERIES}"

# Database
DATABASE_URL = config("DATABASE_URL", None)
DATABASE_PORT = config("DATABASE_PORT", cast=int, default=443)
DATABASE_USER = config("DATABASE_USER", None)
DATABASE_PASSWORD = config("DATABASE_PASSWORD", None)
DATABASE_SCHEMA = config("DATABASE_SCHEMA", default="AIFORCE2").strip()  # Empty means the connection's default schema.
DOCS_TABLE_NAME = config("DOCS_TABLE_NAME", default="kyma_docs")
HANA_HEALTH_CHECK_CACHE_TTL_SECONDS = config(
    "HANA_HEALTH_CHECK_CACHE_TTL_SECONDS", default=300, cast=int
)  # Default 5 minutes

# Encryption (Base64 encoded)
default_private_key_path = config_path.parent / "encryption_key.pem"
ENCRYPTION_PRIVATE_KEY_PATH = config("ENCRYPTION_PRIVATE_KEY_PATH", default=default_private_key_path, cast=str)
# Temporary compatibility allowance for re-presenting the same encrypted credential envelope.
# Set to 0 to enforce strict single-use nonces once all clients send a fresh envelope per request.
NONCE_REPLAY_WINDOW_SECONDS = config("NONCE_REPLAY_WINDOW_SECONDS", default=300, cast=int)  # 5 minutes

# Token limits
TOKEN_USAGE_RESET_INTERVAL = config("TOKEN_USAGE_RESET_INTERVAL", 86400, cast=int)  # 24 hours


K8S_API_PAGINATION_LIMIT = config("K8S_API_PAGINATION_LIMIT", 40, cast=int)

K8S_API_PAGINATION_MAX_PAGE = config("K8S_API_PAGINATION_MAX_PAGE", 1, cast=int)

TOTAL_CHUNKS_LIMIT = config("TOTAL_CHUNKS_LIMIT", 2, cast=int)  # Limit the number of allowed chunking of tool response

TOOL_RESPONSE_TOKEN_COUNT_LIMIT = config("TOOL_RESPONSE_TOKEN_COUNT_LIMIT", 10000, cast=int)

# Chat history summarization: when the raw conversation history exceeds
# CHAT_HISTORY_TOKEN_LIMIT tokens, everything older than the last
# CHAT_HISTORY_KEEP_MESSAGES messages is replaced with a single summary.
CHAT_HISTORY_TOKEN_LIMIT = config("CHAT_HISTORY_TOKEN_LIMIT", 10000, cast=int)
CHAT_HISTORY_KEEP_MESSAGES = config("CHAT_HISTORY_KEEP_MESSAGES", 10, cast=int)

K8S_API_RESOURCES_JSON_FILE = config(
    "K8S_API_RESOURCES_JSON_FILE",
    default=f"{Path(__file__).parent.parent.parent}/config/api_resources.json",
)
K8S_RESOURCE_RELATIONS_JSON_FILE = config(
    "K8S_RESOURCE_RELATIONS_JSON_FILE",
    default=f"{Path(__file__).parent.parent.parent}/config/resource_relations.json",
)

# JSON list of allowed cluster domains (exact host or parent domain), e.g. ["kyma.ondemand.com"].
# Required: an empty list rejects every cluster URL, and the app refuses to start without it.
ALLOWED_K8S_DOMAINS = config("ALLOWED_K8S_DOMAINS", default="[]", cast=json.loads)


def validate_allowed_k8s_domains(domains: object) -> None:
    """Raise RuntimeError unless domains is a non-empty list of non-empty strings."""
    if not isinstance(domains, list) or len(domains) == 0 or not all(isinstance(d, str) and d.strip() for d in domains):
        raise RuntimeError(
            "ALLOWED_K8S_DOMAINS must be a non-empty JSON list of cluster domains, "
            'for example ["kyma.ondemand.com"]. Refusing to start.'
        )


if "pytest" in sys.modules:
    TEST_CLUSTER_URL = config("TEST_CLUSTER_URL", default="")
    TEST_CLUSTER_CA_DATA = config("TEST_CLUSTER_CA_DATA", default="")
    TEST_CLUSTER_AUTH_TOKEN = config("TEST_CLUSTER_AUTH_TOKEN", default="")
    TEST_CLUSTER_CLIENT_CERTIFICATE_DATA = config("TEST_CLUSTER_CLIENT_CERTIFICATE_DATA", default="")
    TEST_CLUSTER_CLIENT_KEY_DATA = config("TEST_CLUSTER_CLIENT_KEY_DATA", default="")
