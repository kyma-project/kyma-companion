"""Regression tests: the REST tool endpoints were removed; only the A2A agent endpoint exposes the tools."""

from http import HTTPStatus

import pytest
from fastapi.testclient import TestClient

from main import app

REMOVED_ROUTES = [
    "/api/tools/k8s/query",
    "/api/tools/k8s/pods/logs",
    "/api/tools/k8s/overview",
    "/api/tools/kyma/query",
    "/api/tools/kyma/resource-version",
    "/api/tools/kyma/search",
]


@pytest.fixture()
def client() -> TestClient:
    """Create a test client for the app."""
    return TestClient(app)


@pytest.mark.parametrize("path", REMOVED_ROUTES)
def test_removed_tool_routes_return_404(client: TestClient, path: str) -> None:
    """Removed REST tool endpoints are no longer served."""
    assert client.post(path, json={}).status_code == HTTPStatus.NOT_FOUND


def test_removed_tool_routes_absent_from_openapi() -> None:
    """Removed REST tool endpoints do not appear in the OpenAPI schema."""
    paths = app.openapi()["paths"]
    for path in REMOVED_ROUTES:
        assert path not in paths
    assert not any(p.startswith(("/api/tools/k8s", "/api/tools/kyma")) for p in paths)
