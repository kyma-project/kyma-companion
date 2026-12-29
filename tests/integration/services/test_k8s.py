import copy
import os
from typing import Any

import pytest

from services.data_sanitizer import DataSanitizer
from services.k8s import K8sAuthHeaders, K8sClient
from utils.exceptions import K8sClientError


@pytest.fixture
def k8s_client() -> K8sClient:
    # Note: These tests uses the same cluster which is used in evaluation tests.
    # read Test cluster information from environment variables.
    # IMPORTANT: These tests use the token based authentication for the k8s cluster.

    api_server = os.environ.get("TEST_CLUSTER_URL", "")
    if api_server == "":
        raise ValueError("TEST_CLUSTER_URL: environment variable not set")

    user_token = os.environ.get("TEST_CLUSTER_AUTH_TOKEN", "")
    if user_token == "":
        raise ValueError("TEST_CLUSTER_AUTH_TOKEN: environment variable not set")

    certificate_authority_data = os.environ.get("TEST_CLUSTER_CA_DATA", "")
    if certificate_authority_data == "":
        raise ValueError("TEST_CLUSTER_CA_DATA: environment variable not set")

    k8s_auth_headers = K8sAuthHeaders(
        x_cluster_url=api_server,
        x_cluster_certificate_authority_data=certificate_authority_data,
        x_k8s_authorization=user_token,
    )

    k8s_auth_headers.validate_headers()

    return K8sClient(
        k8s_auth_headers,
        data_sanitizer=DataSanitizer(),
    )


FAKE_SECRET_NAMESPACE = "kyma-system"
FAKE_SECRET_NAME = "eventing-nats-secret"
FAKE_SECRET_PASSWORD_B64 = "ZmFrZS1wYXNzd29yZA=="  # base64("fake-password"), not a real credential.
FAKE_SECRET_TOKEN = "fake-token"  # not a real credential.


def _fake_secret() -> dict[str, Any]:
    """Hardcoded Secret, shaped like the Kubernetes API returns it, carrying (fake) sensitive data."""
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "type": "Opaque",
        "metadata": {"name": FAKE_SECRET_NAME, "namespace": FAKE_SECRET_NAMESPACE},
        "data": {"password": FAKE_SECRET_PASSWORD_B64},
        "stringData": {"token": FAKE_SECRET_TOKEN},
    }


class _FakeResourceInstance:
    """Minimal stand-in for the dynamic client's ResourceInstance."""

    def __init__(self, data: dict[str, Any]):
        self._data = data

    def to_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)


class _FakeResourceList:
    """Minimal stand-in for the dynamic client's list result."""

    def __init__(self, items: list[dict[str, Any]]):
        self.items = [_FakeResourceInstance(item) for item in items]


class _FakeResource:
    """Minimal stand-in for a resource of the dynamic client (supports list and get)."""

    def __init__(self, objects: list[dict[str, Any]]):
        self._objects = objects

    def get(self, name: str | None = None, namespace: str = "") -> Any:
        if name is None:
            return _FakeResourceList([o for o in self._objects if namespace in ("", o["metadata"]["namespace"])])
        for obj in self._objects:
            if obj["metadata"]["name"] == name and obj["metadata"]["namespace"] == namespace:
                return _FakeResourceInstance(obj)
        raise LookupError(f"{namespace}/{name} not found in fake cluster")


class _FakeResources:
    def __init__(self, objects_by_kind: dict[str, list[dict[str, Any]]]):
        self._objects_by_kind = objects_by_kind

    def get(self, api_version: str, kind: str) -> _FakeResource:
        return _FakeResource(self._objects_by_kind.get(kind, []))


class _FakeDynamicClient:
    """In-memory replacement of the dynamic client; exposes only what K8sClient uses for Secrets."""

    def __init__(self, objects_by_kind: dict[str, list[dict[str, Any]]]):
        self.resources = _FakeResources(objects_by_kind)


@pytest.fixture
def k8s_client_with_fake_secret(k8s_client: K8sClient) -> K8sClient:
    """K8sClient (real code and real DataSanitizer) backed by an in-memory cluster holding one Secret.

    The read-only test token must not read Secrets, so the Secret redaction can't be tested live.
    """
    k8s_client._dynamic_client = _FakeDynamicClient({"Secret": [_fake_secret()], "Event": []})
    return k8s_client


def _assert_secret_is_redacted(secret: dict[str, Any]) -> None:
    assert secret["kind"] == "Secret"
    assert secret["data"] == {}
    assert secret.get("stringData", {}) == {}
    # no sensitive value may survive anywhere in the object.
    assert FAKE_SECRET_PASSWORD_B64 not in str(secret)
    assert FAKE_SECRET_TOKEN not in str(secret)


class TestK8sClientSecrets:
    """Secret handling, tested against an in-memory Secret (live Secrets are not readable by the test token)."""

    def test_list_secrets_redacts_data(self, k8s_client_with_fake_secret):
        # when
        result = k8s_client_with_fake_secret.list_resources(
            api_version="v1", kind="Secret", namespace=FAKE_SECRET_NAMESPACE
        )

        # then
        assert isinstance(result, list)
        assert len(result) > 0
        for item in result:
            assert isinstance(item, dict)
            assert item["apiVersion"] == "v1"
            _assert_secret_is_redacted(item)

    def test_get_secret_redacts_data(self, k8s_client_with_fake_secret):
        # when
        result = k8s_client_with_fake_secret.get_resource(
            api_version="v1", kind="Secret", namespace=FAKE_SECRET_NAMESPACE, name=FAKE_SECRET_NAME
        )

        # then
        assert isinstance(result, dict)
        assert result["apiVersion"] == "v1"
        assert result["metadata"]["name"] == FAKE_SECRET_NAME
        assert result["metadata"]["namespace"] == FAKE_SECRET_NAMESPACE
        _assert_secret_is_redacted(result)

    def test_describe_secret_redacts_data(self, k8s_client_with_fake_secret):
        # when
        result = k8s_client_with_fake_secret.describe_resource(
            api_version="v1", kind="Secret", namespace=FAKE_SECRET_NAMESPACE, name=FAKE_SECRET_NAME
        )

        # then
        assert isinstance(result, dict)
        assert result["metadata"]["name"] == FAKE_SECRET_NAME
        assert result["metadata"]["namespace"] == FAKE_SECRET_NAMESPACE
        _assert_secret_is_redacted(result)
        assert isinstance(result["events"], list)


class TestK8sClient:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "uri",
        [
            # Test case: should be able to call node metrics endpoint.
            "apis/metrics.k8s.io/v1beta1/nodes",
        ],
    )
    async def test_execute_get_api_request(self, k8s_client, uri):
        # when
        result = await k8s_client.execute_get_api_request(uri)

        # then
        # the return type should be a list.
        assert isinstance(result, (dict | list))
        assert "metadata" in result[0]

    @pytest.mark.parametrize(
        "given_api_version, given_kind, given_namespace",
        [
            # Test case: should be able to list deployments in all namespaces.
            (
                "apps/v1",
                "Deployment",
                "",
            ),
            # Test case: should be able to list pods in a specific namespace.
            (
                "v1",
                "Pod",
                "test-deployment-16",
            ),
            # Test case: should be able to list ReplicaSets in a specific namespace.
            (
                "apps/v1",
                "ReplicaSet",
                "kyma-system",
            ),
            # Test case: should be able to list Eventing CRs in a specific namespace.
            (
                "operator.kyma-project.io/v1alpha1",
                "Eventing",
                "kyma-system",
            ),
            # Test case: should be able to list NATS CRs in a specific namespace.
            (
                "operator.kyma-project.io/v1alpha1",
                "NATS",
                "kyma-system",
            ),
            # Test case: should be able to list Function CRs in all namespaces.
            (
                "serverless.kyma-project.io/v1alpha2",
                "Function",
                "",
            ),
        ],
    )
    def test_list_resource(self, k8s_client, given_api_version, given_kind, given_namespace):
        # when
        result = k8s_client.list_resources(api_version=given_api_version, kind=given_kind, namespace=given_namespace)

        # then
        # the return type should be a list.

        assert isinstance(result, list)
        # the list should not be empty.
        assert len(result) > 0
        # each item in the list should be a dictionary.
        for item in result:
            assert isinstance(item, dict)
            assert item["kind"] == given_kind
            assert item["apiVersion"] == given_api_version
            if item["kind"] == "Secret":
                assert item["data"] == {}

    @pytest.mark.parametrize(
        "given_api_version, given_kind, given_namespace, given_name",
        [
            # Test case: should be able to get a deployment.
            (
                "apps/v1",
                "Deployment",
                "kyma-system",
                "eventing-manager",
            ),
            # Test case: should be able to get Eventing CR.
            (
                "operator.kyma-project.io/v1alpha1",
                "Eventing",
                "kyma-system",
                "eventing",
            ),
            # Test case: should be able to get NATS CR.
            (
                "operator.kyma-project.io/v1alpha1",
                "NATS",
                "kyma-system",
                "eventing-nats",
            ),
            # Test case: should be able to get Function CR.
            (
                "serverless.kyma-project.io/v1alpha2",
                "Function",
                "test-function-8",
                "func1",
            ),
        ],
    )
    def test_get_resource(self, k8s_client, given_api_version, given_kind, given_namespace, given_name):
        # when
        result = k8s_client.get_resource(
            api_version=given_api_version,
            kind=given_kind,
            namespace=given_namespace,
            name=given_name,
        )

        # then
        # the return type should be a dict.
        assert isinstance(result, dict)

        assert result["kind"] == given_kind
        assert result["apiVersion"] == given_api_version
        assert result["metadata"]["name"] == given_name
        assert result["metadata"]["namespace"] == given_namespace
        if result["kind"] == "Secret":
            assert result["data"] == {}

    @pytest.mark.parametrize(
        "given_api_version, given_kind, given_namespace, given_name",
        [
            # Test case: should be able to describe a pod.
            (
                "apps/v1",
                "Deployment",
                "test-deployment-16",
                "nginx",
            ),
            # Test case: should be able to describe Eventing CR.
            (
                "operator.kyma-project.io/v1alpha1",
                "Eventing",
                "kyma-system",
                "eventing",
            ),
            # Test case: should be able to describe NATS CR.
            (
                "operator.kyma-project.io/v1alpha1",
                "NATS",
                "kyma-system",
                "eventing-nats",
            ),
            # Test case: should be able to describe Function CR.
            (
                "serverless.kyma-project.io/v1alpha2",
                "Function",
                "test-function-8",
                "func1",
            ),
        ],
    )
    def test_describe_resource(self, k8s_client, given_api_version, given_kind, given_namespace, given_name):
        # when
        result = k8s_client.describe_resource(
            api_version=given_api_version,
            kind=given_kind,
            namespace=given_namespace,
            name=given_name,
        )

        # then
        # the return type should be a dict.
        assert isinstance(result, dict)

        assert result["kind"] == given_kind
        assert result["apiVersion"] == given_api_version
        assert result["metadata"]["name"] == given_name
        assert result["metadata"]["namespace"] == given_namespace
        if result["kind"] == "Secret":
            assert result["data"] == {}

        assert isinstance(result["events"], list)
        if len(result["events"]) > 0:
            for item in result["events"]:
                assert isinstance(item, dict)

    @pytest.mark.parametrize(
        "given_namespace",
        [
            # Test case: should be able to get list of not running pods.
            "test-deployment-16",
            # Test case: should be able to get list of not running pods in all namespaces.
            "",
        ],
    )
    def test_list_not_running_pods(self, k8s_client, given_namespace):
        # when
        result = k8s_client.list_not_running_pods(
            namespace=given_namespace,
        )

        # then
        # the return type should be a list.
        assert isinstance(result, list)
        assert len(result) > 0
        for item in result:
            assert isinstance(item, dict)
            assert item["kind"] == "Pod"
            assert item["apiVersion"] == "v1"
            if given_namespace != "":
                assert item["metadata"]["namespace"] == given_namespace

    @pytest.mark.asyncio
    async def test_list_nodes_metrics(
        self,
        k8s_client,
    ):
        # when
        result = await k8s_client.list_nodes_metrics()

        # then
        # the return type should be a list.
        assert isinstance(result, list)
        assert len(result) > 0
        for item in result:
            assert isinstance(item, dict)
            assert isinstance(item["usage"], dict)
            assert "cpu" in item["usage"]
            assert "memory" in item["usage"]
            assert item["usage"]["cpu"] != ""
            assert item["usage"]["memory"] != ""

    @pytest.mark.parametrize(
        "given_namespace",
        [
            # Test case: should be able to get events from all namespaces.
            "",
            # Test case: should be able to get events from a specific namespace.
            "test-deployment-4",
        ],
    )
    def test_list_k8s_events(self, k8s_client, given_namespace):
        # when
        result = k8s_client.list_k8s_events(namespace=given_namespace)

        # then
        # the return type should be a list.
        assert isinstance(result, list)
        assert len(result) > 0
        for item in result:
            assert isinstance(item, dict)

    @pytest.mark.parametrize(
        "given_namespace",
        [
            # Test case: should be able to get events from all namespaces.
            "",
            # Test case: should be able to get events from a specific namespace.
            "test-deployment-4",
        ],
    )
    def test_list_k8s_warning_events(self, k8s_client, given_namespace):
        # when
        result = k8s_client.list_k8s_warning_events(namespace=given_namespace)

        # then
        # the return type should be a list.
        assert isinstance(result, list)
        assert len(result) > 0
        for item in result:
            assert isinstance(item, dict)
            assert item["type"] == "Warning"

    def test_list_k8s_events_for_resource(self, k8s_client):
        # Kubernetes drops events after ~1h (default), so no fixed resource is guaranteed to have events.
        # Pick a resource that has events right now, like the sibling `test_list_k8s_events` tests rely on.
        # given
        all_events = k8s_client.list_k8s_events(namespace="")
        involved_objects = [
            event["involvedObject"]
            for event in all_events
            if event.get("involvedObject", {}).get("kind")
            and event["involvedObject"].get("name")
            and event["involvedObject"].get("namespace")
        ]
        assert len(involved_objects) > 0, "the test cluster has no namespaced events to test against"
        given = involved_objects[0]

        # when
        result = k8s_client.list_k8s_events_for_resource(
            kind=given["kind"], namespace=given["namespace"], name=given["name"]
        )

        # then
        # the return type should be a list.
        assert isinstance(result, list)
        assert len(result) > 0
        for item in result:
            assert isinstance(item, dict)
            assert item["involvedObject"]["kind"] == given["kind"]
            assert item["involvedObject"]["name"] == given["name"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "name,namespace,container_name,tail_limit",
        [
            # Test case: should be able to get logs of a running pod.
            (
                "eventing-manager-",
                "kyma-system",
                "manager",
                5,
            ),
        ],
    )
    async def test_fetch_pod_logs(self, k8s_client, name, namespace, container_name, tail_limit):
        # given
        # find complete pod name as pod names are dynamic.
        pods = k8s_client.list_resources(api_version="v1", kind="Pod", namespace=namespace)
        # find the first pod with name starting with given name.
        pod_name = next(
            (pod["metadata"]["name"] for pod in pods if pod["metadata"]["name"].startswith(name)),
            None,
        )
        assert pod_name is not None

        # when
        result = await k8s_client.fetch_pod_logs(pod_name, namespace, container_name, tail_limit)

        # then
        # the return type should be PodLogsResult (Pydantic model).
        assert result is not None
        assert hasattr(result, "logs")
        assert hasattr(result.logs, "current_container")
        assert hasattr(result.logs, "previously_terminated_container")

        # Current logs should be a string
        assert isinstance(result.logs.current_container, str)
        assert result.logs.current_container != ""

        # Previous logs might not be available for running pods
        assert isinstance(result.logs.previously_terminated_container, str)

    @pytest.mark.parametrize(
        "given_kind, expected_api_version",
        [
            # Test case: Core API resources
            ("Pod", "v1"),
            ("Secret", "v1"),
            ("ConfigMap", "v1"),
            ("Service", "v1"),
            ("Namespace", "v1"),
            # Test case: Apps API group resources
            ("Deployment", "apps/v1"),
            ("ReplicaSet", "apps/v1"),
            ("StatefulSet", "apps/v1"),
            ("DaemonSet", "apps/v1"),
            # Test case: Kyma custom resources
            ("Function", "serverless.kyma-project.io/v1alpha2"),
            ("Eventing", "operator.kyma-project.io/v1alpha1"),
            ("NATS", "operator.kyma-project.io/v1alpha1"),
        ],
    )
    def test_get_resource_version(self, k8s_client, given_kind, expected_api_version):
        # when
        result = k8s_client.get_resource_version(given_kind)

        # then
        assert isinstance(result, str)
        assert result == expected_api_version

    @pytest.mark.parametrize(
        "given_kind",
        [
            # Test case: Non-existent resource kind
            "NonExistentResource",
            # Test case: Invalid resource kind with special characters
            "Invalid@Resource",
            # Test case: Empty string
            "",
            # Test case: Resource kind that doesn't exist in cluster
            "FakeCustomResource",
            # Test case: Misspelled common resource kind
            "Deployments",  # Should be "Deployment"
            "Pods",  # Should be "Pod"
        ],
    )
    def test_get_resource_version_error_cases(self, k8s_client, given_kind):
        # when & then
        with pytest.raises(ValueError):
            k8s_client.get_resource_version(given_kind)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "description, given_namespace, should_exist",
        [
            (
                "should be able to get a namespace",
                "kyma-system",
                True,
            ),
            (
                "should throw an error for non-existent namespace",
                "non-existent-namespace",
                False,
            ),
        ],
    )
    async def test_get_namespace(self, k8s_client, description, given_namespace, should_exist):
        if not should_exist:
            with pytest.raises((ValueError, K8sClientError)):
                await k8s_client.get_namespace(given_namespace)
            return

        # when
        result = await k8s_client.get_namespace(given_namespace)

        # then
        assert isinstance(result, dict)

        assert result["kind"] == "Namespace"
        assert result["metadata"]["name"] == given_namespace
