import importlib.util
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from decouple import Config, RepositoryEmpty

from utils import settings as settings_module

pytestmark = pytest.mark.unit


def _load_settings_copy(config_path: Path, **env: str):
    """Execute a private copy of utils.settings with an isolated config file and environment."""
    with patch.dict(os.environ, {"CONFIG_PATH": str(config_path), **env}):
        spec = importlib.util.spec_from_file_location("indexer_settings_copy_for_test", settings_module.__file__)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


@pytest.fixture
def empty_config_path(tmp_path: Path) -> Path:
    path = tmp_path / "config.json"
    path.write_text("{}")
    return path


def test_database_schema_defaults_to_aiforce2(empty_config_path):
    """Omitting the schema selects AIFORCE2, matching the Companion default."""
    # Ignore a developer's .env file as well as environment variables.
    with patch("decouple.config", Config(RepositoryEmpty())), patch.dict(os.environ, {}, clear=True):
        loaded = _load_settings_copy(empty_config_path)
    assert loaded.DATABASE_SCHEMA == "AIFORCE2"


@pytest.mark.parametrize("raw_value, expected", [("", ""), ("   ", ""), (" AIFORCE2 ", "AIFORCE2")])
def test_database_schema_from_environment(empty_config_path, raw_value, expected):
    """Whitespace is trimmed; a blank value keeps the connection's default schema."""
    assert expected == _load_settings_copy(empty_config_path, DATABASE_SCHEMA=raw_value).DATABASE_SCHEMA


def test_database_schema_from_json_config(tmp_path):
    """The JSON config takes precedence over the environment and preserves case."""
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"DATABASE_SCHEMA": " Existing-Schema "}))
    loaded = _load_settings_copy(config_path, DATABASE_SCHEMA="other-schema")
    assert loaded.DATABASE_SCHEMA == "Existing-Schema"
