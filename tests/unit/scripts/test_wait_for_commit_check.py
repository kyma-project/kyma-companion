"""Tests of the HTTP part of scripts/python/wait-for-commit-check/run.py against a local server."""

import ast
import importlib.util
import json
import sys
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType

import pytest

RUN_PY = Path(__file__).resolve().parents[3] / "scripts" / "python" / "wait-for-commit-check" / "run.py"
TOKEN = "test-token"
REPO = "owner/repo"
REF = "abc123"
CHECK_RUNS_PATH = f"/repos/{REPO}/commits/{REF}/check-runs"
PAGES = 2

# A response is (status, headers, body); a route gets the server's base URL so that it can build Link headers.
Response = tuple[int, dict[str, str], bytes]
Route = Callable[[str], Response]


def _load_run_module() -> ModuleType:
    """Imports run.py by path (its directory name has dashes, so it is not an importable package)."""
    spec = importlib.util.spec_from_file_location("wait_for_commit_check_run", RUN_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def run_module() -> ModuleType:
    """The script under test."""
    return _load_run_module()


class _Api:
    """A local stand-in for the GitHub API that records every request it receives."""

    def __init__(self) -> None:
        self.routes: dict[str, Route] = {}
        self.requests: list[tuple[str, dict[str, str]]] = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (name required by BaseHTTPRequestHandler)
                api.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                route = api.routes.get(self.path.split("?")[0])
                status, headers, body = route(api.base) if route else (404, {}, b'{"message":"Not Found"}')
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                """Keep the test output quiet."""

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "_Api":
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def api() -> Iterator[_Api]:
    """A running fake GitHub API."""
    with _Api() as server:
        yield server


def _json(body: object, headers: dict[str, str] | None = None, status: int = 200) -> Response:
    return status, {"Content-Type": "application/json", **(headers or {})}, json.dumps(body).encode()


def test_follows_pagination_and_sends_the_expected_request(run_module: ModuleType, api: _Api) -> None:
    api.routes[CHECK_RUNS_PATH] = lambda base: (
        _json({"check_runs": [{"name": "a"}]}, {"Link": f'<{base}{CHECK_RUNS_PATH}?per_page=100&page=2>; rel="next"'})
        if not api.requests[-1][0].endswith("page=2")
        else _json({"check_runs": [{"name": "b"}, {"name": "c"}]})
    )

    result = run_module.fetch_check_runs(REPO, REF, TOKEN, api_base=api.base)

    assert [run["name"] for run in result["check_runs"]] == ["a", "b", "c"]
    first_path, first_headers = api.requests[0]
    assert first_path == f"{CHECK_RUNS_PATH}?per_page=100"
    assert first_headers["authorization"] == f"Bearer {TOKEN}"
    assert first_headers["accept"] == "application/vnd.github+json"
    assert first_headers["x-github-api-version"] == "2022-11-28"
    assert len(api.requests) == PAGES


def test_a_response_without_check_runs_gives_an_empty_list(run_module: ModuleType, api: _Api) -> None:
    api.routes[CHECK_RUNS_PATH] = lambda base: _json({"total_count": 0})

    assert run_module.fetch_check_runs(REPO, REF, TOKEN, api_base=api.base) == {"check_runs": []}


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_an_error_status_raises_with_status_and_body(run_module: ModuleType, api: _Api, status: int) -> None:
    api.routes[CHECK_RUNS_PATH] = lambda base: (status, {}, b'{"message":"nope"}')

    with pytest.raises(Exception, match=rf"API call failed\. Status code: {status}, .*nope"):
        run_module.fetch_check_runs(REPO, REF, TOKEN, api_base=api.base)


def test_a_non_200_success_status_raises(run_module: ModuleType, api: _Api) -> None:
    api.routes[CHECK_RUNS_PATH] = lambda base: (204, {}, b"")

    with pytest.raises(Exception, match=r"Status code: 204"):
        run_module.fetch_check_runs(REPO, REF, TOKEN, api_base=api.base)


def test_a_redirect_is_not_followed(run_module: ModuleType, api: _Api) -> None:
    """urllib would re-send the Authorization header to the redirect target."""
    api.routes[CHECK_RUNS_PATH] = lambda base: (302, {"Location": f"{base}/elsewhere"}, b"")
    api.routes["/elsewhere"] = lambda base: _json({"check_runs": [{"name": "stolen"}]})

    with pytest.raises(Exception, match=r"Status code: 302"):
        run_module.fetch_check_runs(REPO, REF, TOKEN, api_base=api.base)

    assert [path for path, _ in api.requests] == [f"{CHECK_RUNS_PATH}?per_page=100"]


@pytest.mark.parametrize(
    "next_url",
    [
        "https://evil.example/steal",
        "http://127.0.0.1:1/other-port",
        "//evil.example/steal",
    ],
)
def test_a_next_link_outside_the_api_is_refused(run_module: ModuleType, api: _Api, next_url: str) -> None:
    """The token must not be sent anywhere but the API."""
    api.routes[CHECK_RUNS_PATH] = lambda base: _json({"check_runs": []}, {"Link": f'<{next_url}>; rel="next"'})

    with pytest.raises(Exception, match="Refusing to follow a link outside of"):
        run_module.fetch_check_runs(REPO, REF, TOKEN, api_base=api.base)

    assert len(api.requests) == 1


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("", None),
        ('<https://api.github.com/x?page=2>; rel="next"', "https://api.github.com/x?page=2"),
        (
            '<https://api.github.com/x?page=1>; rel="prev", <https://api.github.com/x?page=3>; rel="next", '
            '<https://api.github.com/x?page=5>; rel="last"',
            "https://api.github.com/x?page=3",
        ),
        ('<https://api.github.com/x?page=5>; rel="last", <https://api.github.com/x?page=1>; rel="first"', None),
        ("<https://api.github.com/x?page=2>; rel=next", "https://api.github.com/x?page=2"),
        ('<https://api.github.com/x?page=2>; rel="next-page"', None),
        ("not a link header", None),
    ],
)
def test_next_link_parsing(run_module: ModuleType, header: str | None, expected: str | None) -> None:
    assert run_module._next_link(header) == expected


def test_the_script_uses_the_standard_library_only() -> None:
    """The CI jobs that run it hold secrets and install nothing for it, so it must not import a third-party package."""
    tree = ast.parse(RUN_PY.read_text())
    imported = {
        alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
    } | {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}

    assert imported, "no imports found, the check itself is broken"
    assert sorted(imported - set(sys.stdlib_module_names)) == []
