import importlib.util
import os
from json import JSONDecodeError
from pathlib import Path
from unittest.mock import mock_open, patch

import pytest

from utils import settings as settings_module
from utils.settings import (
    RAG_NUM_QUERIES,
    RAG_TOP_K,
    RETRIEVAL_MODE,
    RetrievalMode,
    load_env_from_json,
    validate_allowed_k8s_domains,
)


@pytest.mark.parametrize(
    "json_content, expected_env_variables",
    [
        (
            # Given: Malformed Json
            # Expected: Exception
            """
            { "VARIABLE_NAME": "value",
            """,
            None,
        ),
        (
            # Given: Valid JSON with two variables
            # Expected: Environment variables are set correctly
            """
            {
                "VARIABLE_NAME": "value",
                "VARIABLE_NAME2": "value2"
            }
            """,
            {"VARIABLE_NAME": "value", "VARIABLE_NAME2": "value2"},
        ),
        (
            # Given: Valid JSON with two variables and a model configuration
            # Expected: Environment variables are set correctly
            """
            {
                "VARIABLE_NAME": "value",
                "VARIABLE_NAME2": "value2",
                "models": [
                    {
                        "name": "single_model",
                        "deployment_id": "single_dep",
                        "temperature": 1
                    }
                ]
            }
            """,
            {"VARIABLE_NAME": "value", "VARIABLE_NAME2": "value2"},
        ),
    ],
)
def test_load_env_from_json(json_content, expected_env_variables):
    with (
        patch.dict(os.environ, {"CONFIG_PATH": "/mocked/config.json"}),
        patch("os.path.exists", return_value=True),
        patch.object(Path, "open", mock_open(read_data=json_content)),
        patch.object(Path, "is_file", return_value=bool(json_content)),
    ):
        if expected_env_variables is None:
            # Then: Expect an exception for malformed JSON
            with pytest.raises(JSONDecodeError):
                load_env_from_json()
        else:
            # When: loading the environment variables from the config.json file
            load_env_from_json()

            # Then: the environment variables are set as expected
            for key, value in expected_env_variables.items():
                assert os.getenv(key) == value

            # Clean up the environment variables
            for key in expected_env_variables:
                os.environ.pop(key)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("reranker", RetrievalMode.RERANKER),
        ("vector", RetrievalMode.VECTOR),
        ("fusion", RetrievalMode.FUSION),
    ],
)
def test_retrieval_mode_accepts_valid_values(value, expected):
    # The RETRIEVAL_MODE setting is cast through RetrievalMode; valid values map to enum members.
    assert RetrievalMode(value) == expected


def test_retrieval_mode_rejects_invalid_value():
    # An unknown mode raises at config-cast time, surfacing a clear error before startup.
    with pytest.raises(ValueError):
        RetrievalMode("bogus")


_EXPECTED_RAG_TOP_K = 5
_EXPECTED_RAG_NUM_QUERIES = 4


def test_retrieval_mode_defaults_to_reranker():
    # With no RETRIEVAL_MODE override, the exported constant is reranker.
    assert RETRIEVAL_MODE == RetrievalMode.RERANKER


def test_rag_pipeline_parameters_default():
    # Verify the exported constants match the intended defaults.
    assert RAG_TOP_K == _EXPECTED_RAG_TOP_K
    assert RAG_NUM_QUERIES == _EXPECTED_RAG_NUM_QUERIES


@pytest.mark.parametrize(
    "description, domains, should_raise",
    [
        ("empty list fails startup", [], True),
        ("not a list fails startup", "kyma.ondemand.com", True),
        ("blank entry fails startup", ["kyma.ondemand.com", " "], True),
        ("non-string entry fails startup", [42], True),
        ("non-empty list of domains is accepted", ["kyma.ondemand.com"], False),
    ],
)
def test_validate_allowed_k8s_domains(description, domains, should_raise):
    if should_raise:
        with pytest.raises(RuntimeError, match="ALLOWED_K8S_DOMAINS must be a non-empty JSON list"):
            validate_allowed_k8s_domains(domains)
    else:
        assert validate_allowed_k8s_domains(domains) is None, description


@pytest.fixture
def empty_config_path(tmp_path: Path) -> Path:
    """An empty JSON config, so executing settings never picks up values from a developer or CI config file."""
    path = tmp_path / "config.json"
    path.write_text("{}")
    return path


def _load_settings_copy(config_path: Path, redis_ssl_enabled: str | None, **extra_env: str):
    """Execute a private copy of utils.settings under a patched environment.

    The shared utils.settings module is left untouched, so other tests keep their imported constants.
    CONFIG_PATH points at an empty config, because load_env_from_json() would otherwise overwrite the patched
    environment with values from the real configuration file.
    """
    env = {"REDIS_USER": "", "REDIS_PASSWORD": "", "CONFIG_PATH": str(config_path), **extra_env}
    with patch.dict(os.environ, env):
        if redis_ssl_enabled is None:
            os.environ.pop("REDIS_SSL_ENABLED", None)
        else:
            os.environ["REDIS_SSL_ENABLED"] = redis_ssl_enabled
        spec = importlib.util.spec_from_file_location("settings_copy_for_test", settings_module.__file__)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


@pytest.mark.parametrize(
    "raw_value, expected",
    [
        (None, False),
        ("true", True),
        ("True", True),
        ("1", True),
        ("false", False),
        ("False", False),
        ("0", False),
        ("off", False),
    ],
)
def test_redis_ssl_enabled_is_parsed_as_boolean(empty_config_path, raw_value, expected):
    """Explicit false values must not enable TLS through string truthiness."""
    loaded = _load_settings_copy(empty_config_path, raw_value)
    assert loaded.REDIS_SSL_ENABLED is expected


def test_redis_ssl_enabled_rejects_invalid_value(empty_config_path):
    """An unrecognised value fails at startup rather than silently enabling TLS."""
    with pytest.raises(ValueError):
        _load_settings_copy(empty_config_path, "maybe")


@pytest.mark.parametrize(
    "ssl_value, expected_scheme",
    [("false", "redis"), ("true", "rediss")],
)
def test_redis_url_scheme_follows_transport(empty_config_path, ssl_value, expected_scheme):
    """The generated REDIS_URL uses the scheme matching the transport the client will use."""
    loaded = _load_settings_copy(empty_config_path, ssl_value, REDIS_HOST="redis.example.com", REDIS_PORT="6380")
    assert loaded.REDIS_URL.startswith(f"{expected_scheme}://redis.example.com:6380/")
