import importlib.util
import json
import os
from json import JSONDecodeError
from pathlib import Path
from unittest.mock import mock_open, patch

import pytest
from decouple import Config, RepositoryEmpty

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
        ("", False),
        ("true", True),
        ("True", True),
        ("1", True),
        ("yes", True),
        ("y", True),
        (" true", True),
        ("true ", True),
        ("false", False),
        ("False", False),
        ("0", False),
        ("off", False),
        ("n", False),
        (" false ", False),
    ],
)
def test_redis_ssl_enabled_is_parsed_as_boolean(empty_config_path, raw_value, expected):
    """Explicit false values must not enable TLS through string truthiness; surrounding whitespace is ignored."""
    loaded = _load_settings_copy(empty_config_path, raw_value)
    assert loaded.REDIS_SSL_ENABLED is expected


@pytest.mark.parametrize("raw_value", ["maybe", "enabled", "None", "1.0", "tru e"])
def test_redis_ssl_enabled_rejects_invalid_value(empty_config_path, raw_value):
    """An unrecognised value fails at startup rather than silently enabling or disabling TLS."""
    with pytest.raises(ValueError, match="Invalid truth value"):
        _load_settings_copy(empty_config_path, raw_value)


@pytest.mark.parametrize(
    "json_value, expected",
    [(True, True), (False, False), ("true", True), ("false", False), (1, True), (0, False)],
)
def test_redis_ssl_enabled_from_json_config(tmp_path, json_value, expected):
    """Values from the JSON config (stringified by load_env_from_json) follow the same boolean parsing."""
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"REDIS_SSL_ENABLED": json_value}))
    loaded = _load_settings_copy(config_path, None)
    assert loaded.REDIS_SSL_ENABLED is expected


def test_redis_ssl_enabled_rejects_json_null(tmp_path):
    """A JSON null becomes the string "None" and must fail loudly instead of being read as a boolean."""
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"REDIS_SSL_ENABLED": None}))
    with pytest.raises(ValueError, match="Invalid truth value"):
        _load_settings_copy(config_path, None)


@pytest.mark.parametrize("raw_value, expected", [("", ""), ("   ", ""), (" AIFORCE2 ", "AIFORCE2")])
def test_database_schema_from_environment(empty_config_path, raw_value, expected):
    """Schema configuration trims whitespace and treats blank values as the default schema."""
    loaded = _load_settings_copy(empty_config_path, None, DATABASE_SCHEMA=raw_value)
    assert expected == loaded.DATABASE_SCHEMA


def test_database_schema_defaults_to_aiforce2(empty_config_path):
    """Omitting the schema selects AIFORCE2 independently of the login user."""
    # Ignore a developer's .env file as well as environment variables.
    with patch("decouple.config", Config(RepositoryEmpty())), patch.dict(os.environ, {}, clear=True):
        loaded = _load_settings_copy(empty_config_path, None)
    assert loaded.DATABASE_SCHEMA == "AIFORCE2"


def test_database_schema_from_json_config(tmp_path):
    """The JSON schema setting takes precedence over the environment and preserves case."""
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"DATABASE_SCHEMA": " Existing-Schema "}))
    loaded = _load_settings_copy(config_path, None, DATABASE_SCHEMA="other-schema")
    assert loaded.DATABASE_SCHEMA == "Existing-Schema"


def test_redis_user_surrounding_whitespace_is_ignored(empty_config_path):
    """A whitespace-padded or whitespace-only REDIS_USER must not be sent as an ACL username."""
    assert _load_settings_copy(empty_config_path, None, REDIS_USER="  svc-user ").REDIS_USER == "svc-user"
    assert _load_settings_copy(empty_config_path, None, REDIS_USER="   ").REDIS_USER == ""
