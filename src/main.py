import logging
import sys
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from starlette.responses import JSONResponse

from agents.common.constants import ERROR_RATE_LIMIT_CODE
from routers.cluster_region_api import router as cluster_region_router
from routers.k8s_tools_api import router as k8s_tools_router
from routers.kyma_agent_a2a import build_kyma_a2a_app
from routers.kyma_tools_api import router as kyma_tools_router
from routers.probes import router as probes_router
from routers.public_key import router as public_key_router
from services.k8s import get_allowed_k8s_domains
from services.metrics import CustomMetrics
from utils.exceptions import K8sClientError
from utils.logging import get_logger, reconfigure_logging
from utils.settings import HOST, KYMA_A2A_BASE_URL, PORT, validate_allowed_k8s_domains

logger = get_logger(__name__)
access_logger = get_logger("access")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Lifespan event handler: reconfigure logging and check required settings at startup."""
    # Only reconfigure logging when NOT running tests
    # During tests, logging is already configured by utils.logging on import
    if "pytest" not in sys.modules:
        # Reconfigure logging after uvicorn has applied its config
        reconfigure_logging()
    # Fail hard when the cluster URL allowlist is missing or invalid. This runs
    # unconditionally so the production invariant is the same under any runner.
    try:
        validate_allowed_k8s_domains(get_allowed_k8s_domains())
    except RuntimeError:
        logger.critical("Startup failed: ALLOWED_K8S_DOMAINS is missing or invalid.")
        raise
    yield


# Paths that log at DEBUG on 200 and WARNING on non-200, instead of INFO
LOW_VERBOSITY_PATHS = frozenset(["/healthz", "/readyz", "/metrics"])
MEDIA_TYPE_SSE = "text/event-stream"

app = FastAPI(
    title="Joule",
    lifespan=lifespan,
)


SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-site",
}

# Paths that serve interactive documentation and need the relaxed CSP.
RELAXED_PATHS = frozenset(["/docs"])


@app.middleware("http")
async def security_headers_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Inject baseline security HTTP headers on every response (SEC-390)."""
    response = await call_next(request)
    if request.url.path in RELAXED_PATHS:
        return response

    content_type = response.headers.get("content-type", "")
    is_sse = MEDIA_TYPE_SSE in content_type

    for header, value in SECURITY_HEADERS.items():
        if header not in response.headers:
            # SSE streams require Cache-Control: no-cache so intermediary
            # proxies allow the stream to flow.  Skip overriding it with
            # no-store to keep SSE compatible.
            if is_sse and header == "Cache-Control":
                continue
            response.headers[header] = value
    return response


@app.middleware("http")
async def logging_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Log HTTP requests with appropriate log levels and timing.

    - /healthz, /readyz, /metrics with 200 -> DEBUG
    - /healthz, /readyz, /metrics with non-200 -> WARNING
    - all other requests -> INFO
    """
    start_time = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - start_time) * 1000

    # Determine log level based on path and status
    if request.url.path in LOW_VERBOSITY_PATHS:
        level = logging.DEBUG if response.status_code == HTTPStatus.OK else logging.WARNING
    else:
        level = logging.INFO

    # Log with structured data (works well with JSON formatter)
    client_host = request.client.host if request.client else "unknown"
    route = request.scope.get("route") if isinstance(request.scope, dict) else None
    route_path = getattr(route, "path", "<unmatched>")
    access_logger.log(
        level,
        f'{client_host} - "{request.method} {route_path}" {response.status_code}',
        extra={
            "method": request.method,
            "path": route_path,
            "status_code": response.status_code,
            "duration_ms": round(duration_ms, 2),
            "client": client_host,
        },
    )

    return response


@app.middleware("http")
async def monitor_http_requests(req: Request, call_next: Any) -> Any:
    """A middleware to monitor HTTP requests."""
    return await CustomMetrics().monitor_http_requests(req, call_next)


@app.exception_handler(HTTPException)
@app.exception_handler(RequestValidationError)
@app.exception_handler(ResponseValidationError)
async def custom_http_exception_handler(
    request: Request,
    exc: HTTPException | RequestValidationError | ResponseValidationError,
) -> JSONResponse:
    """An Exception Handler for HTTPException."""
    logger.error("Request failed (%s)", type(exc).__name__)
    return handle_http_exception(exc)


@app.exception_handler(Exception)
async def custom_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Exception Handler all exceptions other than HTTPException."""
    logger.error("Request failed (%s)", type(exc).__name__)
    return JSONResponse(
        status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
        content={
            "error": "Internal Server Error",
            "message": "An unexpected error occurred. Please try again later.",
        },
    )


def handle_http_exception(
    exc: HTTPException | RequestValidationError | ResponseValidationError,
) -> JSONResponse:
    """Handles known HTTPException status codes."""
    exc_detail: Any = []
    if isinstance(exc, HTTPException):
        status = exc.status_code
        # Preserve Kubernetes status behavior using the safe public error message.
        if isinstance(exc.__cause__, K8sClientError):
            return JSONResponse(
                status_code=status,
                content={"detail": exc.__cause__.public_message},
            )
    elif isinstance(exc, ResponseValidationError):
        # Retain the existing 422 convention without serializing backend response data.
        return JSONResponse(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            content={"error": "Validation Error", "message": "Response validation failed"},
        )
    elif isinstance(exc, RequestValidationError):
        status = HTTPStatus.UNPROCESSABLE_ENTITY
        # Validator messages, input, context and dynamic field names can contain credentials.
        exc_detail = [{"type": "validation_error", "msg": "Invalid request data"} for _ in exc.errors()]
    else:
        status = HTTPStatus.INTERNAL_SERVER_ERROR

    default_response = {
        "error": "Request Error",
        "message": "An error occurred, Please try again later.",
    }

    response_map = {
        HTTPStatus.UNAUTHORIZED: {
            "error": "Unauthorized",
            "message": "Authentication failed",
        },
        HTTPStatus.FORBIDDEN: {
            "error": "Unauthorized",
            "message": "Authentication failed",
        },
        HTTPStatus.NOT_FOUND: {
            "error": "Not Found",
            "message": "Requested resource not found",
        },
        HTTPStatus.BAD_REQUEST: {
            "error": "Bad Request",
            "message": "Invalid request format or parameters",
        },
        HTTPStatus.UNPROCESSABLE_ENTITY: {
            "error": "Validation Error",
            "message": "Request validation failed",
            "detail": exc_detail,
        },
        HTTPStatus.METHOD_NOT_ALLOWED: {
            "error": "Method Not Allowed",
            "message": "HTTP method not supported for this endpoint",
        },
        HTTPStatus.INTERNAL_SERVER_ERROR: {
            "error": "Internal Server Error",
            "message": "Something went wrong.",
        },
        HTTPStatus.REQUEST_TIMEOUT: {
            "error": "Request Timeout",
            "message": "Request took too long to process",
        },
    }

    if status == ERROR_RATE_LIMIT_CODE:
        return JSONResponse(
            status_code=ERROR_RATE_LIMIT_CODE,
            content=exc.detail,
            headers=exc.headers,
        )

    return JSONResponse(
        status_code=status,
        content=response_map.get(HTTPStatus(status), default_response),
    )


app.include_router(k8s_tools_router)
app.include_router(kyma_tools_router)
app.mount("/api/agent/kyma", build_kyma_a2a_app(base_url=KYMA_A2A_BASE_URL))
app.include_router(cluster_region_router)
app.include_router(public_key_router)
app.include_router(probes_router)


@app.get("/")
async def root() -> dict:
    """The root endpoint of the API."""
    return {"message": "Joule!"}


@app.get("/metrics")
async def metrics() -> Response:
    """The endpoint to expose the metrics."""
    return CustomMetrics().generate_http_response()


if __name__ == "__main__":
    # Logging is already configured in utils.logging
    # Disable uvicorn's log config to use our custom configuration
    # Host and port are loaded from settings (configurable via environment variables)
    uvicorn.run(app, host=HOST, port=PORT, log_config=None)
