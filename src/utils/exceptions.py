import json
from http import HTTPStatus

from fastapi import HTTPException
from kubernetes.client.exceptions import ApiException

# HTTP status code validation range
# Covers standard codes (100-511) and common non-standard codes up to 599
_MIN_HTTP_STATUS_CODE = 100  # HTTPStatus.CONTINUE
_MAX_HTTP_STATUS_CODE = 599  # Extended range for non-standard codes


def parse_k8s_error_response(error_text: str) -> str:
    """
    Parse Kubernetes API error response and extract human-readable message.
    """
    try:
        error_json = json.loads(error_text)
        return str(error_json.get("message", error_text))
    except (json.JSONDecodeError, AttributeError, KeyError, TypeError):
        # If parsing fails for any reason, return the original text
        return error_text


class NoLogsAvailableError(Exception):
    """
    Exception raised when no logs or diagnostic information is available for a pod.

    This is raised by fetch_pod_logs when:
    - Current container logs are not available
    - Previous container logs are not available
    - No useful diagnostic information exists
    """

    def __init__(self, message: str, pod: str, namespace: str, container: str = ""):
        self.message = message
        self.pod = pod
        self.namespace = namespace
        self.container = container
        super().__init__(message)


class K8sClientError(Exception):
    """
    Custom exception for K8s client operations.

    This exception is used to wrap errors from Kubernetes operations,
    providing a unified error format with HTTP status codes and context.
    """

    def __init__(
        self,
        message: str,
        status_code: int = HTTPStatus.INTERNAL_SERVER_ERROR,
        uri: str = "",
        tool_name: str = "",
    ):
        self.message = message
        self.status_code = status_code
        self.uri = uri
        self.tool_name = tool_name
        super().__init__(self._format_message())

    @classmethod
    def from_exception(
        cls,
        exception: Exception,
        tool_name: str,
        uri: str = "",
    ) -> "K8sClientError":
        """
        Create K8sClientError from an exception,
        extracting status code only from known Kubernetes exception types.

        Only Kubernetes ApiException status codes are extracted to ensure
        reliability and avoid misinterpreting custom exception status attributes.
        All other exceptions default to 500 Internal Server Error.
        """
        # If the exception is already a K8sClientError, preserve its status code and message
        if isinstance(exception, cls):
            return cls(
                message=exception.message,
                status_code=exception.status_code,
                uri=uri or exception.uri,
                tool_name=tool_name,
            )

        status_code: int = HTTPStatus.INTERNAL_SERVER_ERROR

        # Only extract status from Kubernetes ApiException that comes from HTTP response
        if isinstance(exception, ApiException):
            try:
                code = int(exception.status)
                # Validate it's a reasonable HTTP status code
                if _MIN_HTTP_STATUS_CODE <= code <= _MAX_HTTP_STATUS_CODE:
                    status_code = code
            except (ValueError, TypeError):
                # Invalid status value, fall back to default 500
                pass

        return cls(
            message=str(exception),
            status_code=status_code,
            uri=uri,
            tool_name=tool_name,
        )

    def _format_message(self) -> str:
        """Use the safe public message when frameworks stringify tool exceptions."""
        return self.public_message

    @property
    def public_message(self) -> str:
        """Return useful status information without backend text or resource identifiers."""
        return public_http_error_message(self.status_code, "Kubernetes API request failed")

    def __str__(self) -> str:
        return self._format_message()

    def __repr__(self) -> str:
        # Return the same format as __str__ for LangChain ToolNode
        # compatibility. LangChain uses repr(exception) when formatting
        # tool error messages
        return self._format_message()


def public_http_error_message(status_code: int, prefix: str = "Request failed") -> str:
    """Describe an HTTP failure using only its numeric status and standard reason."""
    if not _MIN_HTTP_STATUS_CODE <= status_code <= _MAX_HTTP_STATUS_CODE:
        status_code = HTTPStatus.INTERNAL_SERVER_ERROR
    try:
        phrase = HTTPStatus(status_code).phrase
    except ValueError:
        phrase = "Unknown status"
    return f"{prefix} (HTTP {status_code}: {phrase})."


def public_error_message(error: Exception) -> str:
    """Return a stable public or model-facing message for recognized backend errors."""
    if isinstance(error, K8sClientError):
        return error.public_message
    if isinstance(error, NoLogsAvailableError):
        return "No pod logs or diagnostic information are available."
    if isinstance(error, HTTPException):
        return public_http_error_message(error.status_code)
    if isinstance(error, ApiException):
        status = error.status if isinstance(error.status, int) else HTTPStatus.INTERNAL_SERVER_ERROR
        return public_http_error_message(status, "Kubernetes API request failed")
    return "The operation failed. Please try again later."
