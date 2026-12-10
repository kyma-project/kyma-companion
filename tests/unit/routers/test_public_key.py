import base64
from http import HTTPStatus
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from main import app
from routers import public_key
from services.encryption_cache import get_encryption_cache
from utils.settings import REDIS_TTL

_CLIENT_PUBLIC_KEY = ec.derive_private_key(1, ec.SECP521R1()).public_key()
_VALID_PUBLIC_KEY = base64.b64encode(
    _CLIENT_PUBLIC_KEY.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
).decode()
_COMPRESSED_PUBLIC_KEY = base64.b64encode(
    _CLIENT_PUBLIC_KEY.public_bytes(Encoding.X962, PublicFormat.CompressedPoint)
).decode()
_WRONG_CURVE_PUBLIC_KEY = base64.b64encode(
    ec.derive_private_key(1, ec.SECP256R1()).public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
).decode()


class MockEncryptionCache:
    def __init__(self, should_fail: bool = False):
        self.should_fail = should_fail
        self.saved: dict[str, tuple[str, int | None]] = {}

    async def save_client_public_key(self, session_id: str, public_key: str) -> None:
        if self.should_fail:
            raise RuntimeError("encryption cache save failed")
        self.saved[session_id] = (public_key, REDIS_TTL)


@pytest.mark.parametrize(
    "description, companion_key, should_fail, request_body, expected_status, expected_body, expected_saved",
    [
        pytest.param(
            "valid request stores the client public key and returns session ID and companion public key",
            "companion-public-key",
            False,
            {"public_key": _VALID_PUBLIC_KEY},
            HTTPStatus.OK,
            {"session_id": "session-123", "companion_public_key": "companion-public-key"},
            (_VALID_PUBLIC_KEY, REDIS_TTL),
            id="success",
        ),
        pytest.param(
            "returns 500 when the Redis write raises an exception",
            "companion-public-key",
            True,
            {"public_key": _VALID_PUBLIC_KEY},
            HTTPStatus.INTERNAL_SERVER_ERROR,
            None,
            None,
            id="redis_write_fails",
        ),
        pytest.param(
            "returns 500 when the companion public key is not available",
            RuntimeError("EC private key is not available"),
            False,
            {"public_key": _VALID_PUBLIC_KEY},
            HTTPStatus.INTERNAL_SERVER_ERROR,
            None,
            None,
            id="companion_key_missing",
        ),
        pytest.param(
            "returns 422 when the request body is missing the public_key field",
            "companion-public-key",
            False,
            {},
            HTTPStatus.UNPROCESSABLE_ENTITY,
            None,
            None,
            id="request_public_key_missing",
        ),
        pytest.param(
            "returns 422 when public_key is an empty string",
            "companion-public-key",
            False,
            {"public_key": ""},
            HTTPStatus.UNPROCESSABLE_ENTITY,
            None,
            None,
            id="request_public_key_empty",
        ),
        pytest.param(
            "rejects arbitrary data even when it is within max_length (512 characters)",
            "companion-public-key",
            False,
            {"public_key": "a" * 512},
            HTTPStatus.UNPROCESSABLE_ENTITY,
            None,
            None,
            id="request_public_key_at_max_length",
        ),
        pytest.param(
            "returns 422 when public_key exceeds max_length (513 characters)",
            "companion-public-key",
            False,
            {"public_key": "a" * 513},
            HTTPStatus.UNPROCESSABLE_ENTITY,
            None,
            None,
            id="request_public_key_exceeds_max_length",
        ),
    ],
)
def test_post_public_key(
    monkeypatch: pytest.MonkeyPatch,
    description: str,
    companion_key: str,
    should_fail: bool,
    request_body: dict,
    expected_status: HTTPStatus,
    expected_body: dict | None,
    expected_saved: tuple | None,
):
    encryption_cache = MockEncryptionCache(should_fail=should_fail)
    monkeypatch.setitem(app.dependency_overrides, get_encryption_cache, lambda: encryption_cache)
    create_session = Mock(return_value="session-123")
    monkeypatch.setattr(public_key, "create_session_id", create_session)

    mock_key_store = Mock()
    if isinstance(companion_key, Exception):
        mock_key_store.get_public_key_str.side_effect = companion_key
    else:
        mock_key_store.get_public_key_str.return_value = companion_key
    key_store = Mock(return_value=mock_key_store)
    monkeypatch.setattr(public_key, "KeyStore", key_store)

    client = TestClient(app, raise_server_exceptions=False)
    response = client.post("/api/public-key", json=request_body)

    assert response.status_code == expected_status, description
    if expected_body is not None:
        assert response.json() == expected_body, description
    if expected_saved is not None:
        assert encryption_cache.saved["session-123"] == expected_saved, description
    else:
        assert encryption_cache.saved == {}
    if expected_status == HTTPStatus.UNPROCESSABLE_ENTITY:
        create_session.assert_not_called()
        key_store.assert_not_called()


@pytest.mark.parametrize(
    "key",
    [
        "not-base64!",
        _VALID_PUBLIC_KEY + "!",
        _VALID_PUBLIC_KEY + "\n",
        "é",
        base64.b64encode(b"synthetic arbitrary bytes").decode(),
        base64.b64encode(b"\x04" + bytes(132)).decode(),
        _COMPRESSED_PUBLIC_KEY,
        _WRONG_CURVE_PUBLIC_KEY,
    ],
)
def test_invalid_key_rejected_without_session_or_redis_write(monkeypatch, key):
    encryption_cache = MockEncryptionCache()
    monkeypatch.setitem(app.dependency_overrides, get_encryption_cache, lambda: encryption_cache)
    create_session = Mock()
    key_store = Mock()
    monkeypatch.setattr(public_key, "create_session_id", create_session)
    monkeypatch.setattr(public_key, "KeyStore", key_store)
    response = TestClient(app, raise_server_exceptions=False).post("/api/public-key", json={"public_key": key})
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert encryption_cache.saved == {}
    create_session.assert_not_called()
    key_store.assert_not_called()
