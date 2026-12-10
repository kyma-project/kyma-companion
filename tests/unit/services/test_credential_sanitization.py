"""Regression coverage for credentials in workload and structured string values."""

import copy
import json

import pytest

from services.data_sanitizer import REDACTED_VALUE, DataSanitizer
from utils.config import DataSanitizationConfig


@pytest.fixture
def sanitizer():
    """Use the default server sanitizer without retaining singleton configuration."""
    DataSanitizer._instances = {}
    return DataSanitizer()


def workload(kind, container_field):
    """Build a valid synthetic workload with all supported credential locations."""
    container = {
        "name": "app",
        "image": "example.invalid/application:latest",
        "command": ["application", "--password", "synth-command-secret", "--verbose"],
        "args": ["--client-secret=synth-argument-secret", "password=synth-inline-secret", "--port", "8080"],
        "env": [
            {"name": "SERVICE_PASSWORD", "value": "synth-env-secret"},
            {"name": "CONNECTION", "value": "password=synth-connection-secret"},
            {"name": "NORMAL_VAR", "value": "safe-value"},
            {"name": "SERVICE_TOKEN", "valueFrom": {"secretKeyRef": {"name": "credentials", "key": "token"}}},
        ],
    }
    pod_spec = {container_field: [container], "imagePullSecrets": [{"name": "registry-credentials"}]}
    if kind == "Pod":
        spec = pod_spec
    elif kind == "CronJob":
        spec = {"schedule": "* * * * *", "jobTemplate": {"spec": {"template": {"spec": pod_spec}}}}
    else:
        spec = {"template": {"spec": pod_spec}}
    return {"kind": kind, "metadata": {"name": "application"}, "spec": spec}


def pod_spec_for(obj):
    """Locate the Pod spec in a synthetic workload."""
    if obj["kind"] == "Pod":
        return obj["spec"]
    if obj["kind"] == "CronJob":
        return obj["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return obj["spec"]["template"]["spec"]


@pytest.mark.parametrize("kind", ["Pod", "Deployment", "Job", "CronJob"])
@pytest.mark.parametrize("container_field", ["containers", "initContainers", "ephemeralContainers"])
@pytest.mark.parametrize("as_list", [False, True])
def test_all_workload_containers_redacted_without_losing_references(sanitizer, kind, container_field, as_list):
    obj = workload(kind, container_field)
    original = copy.deepcopy(obj)
    source = {"kind": kind + "List", "items": [obj]} if as_list else obj
    result = sanitizer.sanitize(source)
    result_obj = result["items"][0] if as_list else result
    serialized = json.dumps(result)
    assert "synth-" not in serialized
    assert obj == original
    result_spec = pod_spec_for(result_obj)
    container = result_spec[container_field][0]
    assert container["command"] == ["application", "--password", REDACTED_VALUE, "--verbose"]
    assert container["args"][-2:] == ["--port", "8080"]
    assert container["env"][0]["value"] == REDACTED_VALUE
    assert container["env"][2] == {"name": "NORMAL_VAR", "value": "safe-value"}
    assert container["env"][3]["valueFrom"] == original_spec_token_reference(original, container_field)
    assert result_spec["imagePullSecrets"] == [{"name": "registry-credentials"}]


def original_spec_token_reference(original, container_field):
    """Return the unchanged Kubernetes secret reference from a workload."""
    return pod_spec_for(original)[container_field][0]["env"][3]["valueFrom"]


@pytest.mark.parametrize(
    "text",
    ["password=synth-password", "api_key=synth-apikey", "Bearer synth-bearer", "Authorization: Basic c3ludGhldGlj"],
)
def test_structured_string_leaves_use_raw_text_credential_policy(sanitizer, text):
    source = {
        "kind": "ConfigMap",
        "data": {"connection": text, "nested": [text, [text, {"description": text, "password": "synth-field"}]]},
    }
    original = copy.deepcopy(source)
    sanitized_text = sanitizer.sanitize(text)
    assert sanitized_text != text
    result = sanitizer.sanitize(source)
    assert result["data"]["connection"] == sanitized_text
    assert result["data"]["nested"] == [
        sanitized_text,
        [sanitized_text, {"description": sanitized_text, "password": REDACTED_VALUE}],
    ]
    assert source == original


def test_top_level_list_strings_and_objects_share_credential_policy(sanitizer):
    result = sanitizer.sanitize(["password=synth-secret", {"description": "password=synth-secret"}])
    assert result == ["{{REDACTED}}", {"description": "{{REDACTED}}"}]


def test_partial_templates_and_other_container_types_continue_to_be_processed(sanitizer):
    obj = {
        "kind": "Deployment",
        "spec": {
            "template": {
                "spec": {"initContainers": [{"name": "init", "env": [{"name": "PASSWORD", "value": "synth-secret"}]}]}
            }
        },
    }
    result = sanitizer.sanitize(obj)
    assert result["spec"]["template"]["spec"]["initContainers"][0]["env"][0]["value"] == REDACTED_VALUE
    assert sanitizer.sanitize({"kind": "CronJob", "spec": {"jobTemplate": {}}}) == {
        "kind": "CronJob",
        "spec": {"jobTemplate": {}},
    }


def test_configured_credential_rules_apply_to_all_structured_leaves():
    DataSanitizer._instances = {}
    configured = DataSanitizer(
        DataSanitizationConfig(sensitive_field_names=[], regex_patterns=[r"synth-custom-secret"])
    )
    assert configured.sanitize({"description": ["synth-custom-secret"]}) == {"description": ["{{REDACTED}}"]}


def test_custom_configuration_without_regex_patterns_keeps_safe_values():
    DataSanitizer._instances = {}
    configured = DataSanitizer(DataSanitizationConfig(sensitive_field_names=["password"]))
    assert configured.sanitize({"description": "safe-value", "password": "synth-secret"}) == {
        "description": "safe-value",
        "password": REDACTED_VALUE,
    }


def test_sensitive_flag_value_spanning_command_and_args_is_redacted(sanitizer):
    obj = {
        "kind": "Pod",
        "spec": {"containers": [{"command": ["app", "--password"], "args": ["synth-secret", "--verbose"]}]},
    }
    result = sanitizer.sanitize(obj)["spec"]["containers"][0]
    assert result["command"] == ["app", "--password"]
    assert result["args"] == [REDACTED_VALUE, "--verbose"]


@pytest.mark.parametrize(
    "command, expected",
    [
        ("app --password synth-secret --verbose", f"app --password {REDACTED_VALUE} --verbose"),
        ("app --client-secret 'synth secret' --port 8080", f"app --client-secret {REDACTED_VALUE} --port 8080"),
        ('app --api-key "synth secret"; echo ready', "app --api-{{REDACTED}} echo ready"),
        ("app --password=synth-secret --verbose", "app --{{REDACTED}} --verbose"),
        ("app --verbose --port 8080", "app --verbose --port 8080"),
    ],
)
def test_credentials_inside_shell_commands_are_redacted(sanitizer, command, expected):
    obj = {
        "kind": "Pod",
        "spec": {"containers": [{"command": ["sh", "-c", command], "args": ["safe-value"]}]},
    }
    result = sanitizer.sanitize(obj)["spec"]["containers"][0]
    assert result["command"] == ["sh", "-c", expected]
    assert result["args"] == ["safe-value"]


def test_workload_configuration_without_sensitive_env_vars_does_not_fail():
    DataSanitizer._instances = {}
    configured = DataSanitizer(DataSanitizationConfig(sensitive_field_names=["password"]))
    obj = {
        "kind": "Pod",
        "spec": {"containers": [{"env": [{"name": "SAFE", "value": "safe-value"}]}]},
    }
    # A custom resource list opts this Pod into workload handling.
    configured.config.resources_to_sanitize = ["Pod"]
    assert configured.sanitize(obj) == obj
