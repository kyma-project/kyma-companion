"""
Unit tests for routers/common.py shared dependencies and utilities.
"""

import hashlib
import json
from http import HTTPStatus
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import HTTPException

from routers.common import (
    get_k8s_auth_headers_from_encrypted_payload,
    load_conversation_history,
    save_conversation_history,
)
from services.encryption_cache import IEncryptionCache
from services.k8s import K8sAuthHeaders

_MOCK_PRIVATE_KEY = Mock()
_VALID_PAYLOAD = {
    "x-cluster-url": "https://api.test-cluster.example.com",
    "x-cluster-certificate-authority-data": "dGVzdC1jYS1kYXRh",
    "x-k8s-authorization": "Bearer test-token",
}
_VALID_PAYLOAD_BYTES = json.dumps(_VALID_PAYLOAD).encode()


def _redis_wrapper(stored_value: str | None = None) -> tuple[MagicMock, MagicMock]:
    wrapper = MagicMock()
    wrapper.has_connection.return_value = True
    connection = MagicMock()
    connection.get = AsyncMock(return_value=stored_value)
    connection.eval = AsyncMock()
    wrapper.get_connection.return_value = connection
    return wrapper, connection


@pytest.mark.asyncio
async def test_conversation_history_gets_stable_instance_id_on_first_save():
    from langchain_core.messages import HumanMessage

    redis, connection = _redis_wrapper()
    await save_conversation_history(redis, "session", [HumanMessage(content="hello")])

    args = connection.eval.await_args.args
    assert args[3] == f"kyma_agent_conversation_instance:{hashlib.sha256(b'session').hexdigest()}"
    assert json.loads(args[4]) == [{"type": "human", "content": "hello"}]
    assert len(args[6]) == 64  # noqa: PLR2004  # random new-generation ID
    assert args[7] == hashlib.sha256(b"hello").hexdigest()  # legacy migration ID


@pytest.mark.asyncio
async def test_conversation_history_keeps_list_format_for_rolling_compatibility():
    from langchain_core.messages import HumanMessage

    stored = json.dumps([{"type": "human", "content": "hello"}])
    redis, connection = _redis_wrapper(stored)

    loaded = await load_conversation_history(redis, "session")
    await save_conversation_history(redis, "session", [HumanMessage(content="hello again")])

    assert len(loaded) == 1 and loaded[0].content == "hello"
    assert json.loads(connection.eval.await_args.args[4]) == [{"type": "human", "content": "hello again"}]


@pytest.mark.asyncio
async def test_conversation_history_supplies_legacy_fingerprint_for_atomic_migration():
    from langchain_core.messages import HumanMessage

    stored = json.dumps([{"type": "human", "content": "hello"}])
    redis, connection = _redis_wrapper(stored)
    await save_conversation_history(redis, "session", [HumanMessage(content="hello")])

    assert connection.eval.await_args.args[7] == hashlib.sha256(b"hello").hexdigest()


@pytest.mark.asyncio
async def test_malformed_history_can_be_replaced_with_valid_list():
    from langchain_core.messages import HumanMessage

    redis, connection = _redis_wrapper("{malformed")
    assert await load_conversation_history(redis, "session") == []

    await save_conversation_history(redis, "session", [HumanMessage(content="fresh")])

    assert json.loads(connection.eval.await_args.args[4]) == [{"type": "human", "content": "fresh"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "description, private_key_b64, x_encrypted_key, x_client_iv, x_target_cluster_encrypted, decrypt_effect, decrypt_return, expected_status, expected_detail_fragment, expected_fields",
    [
        pytest.param(
            "valid encrypted payload is decrypted and parsed into K8sAuthHeaders",
            _MOCK_PRIVATE_KEY,
            "enc-key",
            "iv",
            "enc-data",
            None,
            _VALID_PAYLOAD_BYTES,
            None,
            None,
            {
                "x_cluster_url": "https://api.test-cluster.example.com",
                "x_cluster_certificate_authority_data": "dGVzdC1jYS1kYXRh",
                "x_k8s_authorization": "Bearer test-token",
            },
            id="success",
        ),
        pytest.param(
            "raises 422 when the server private key is not available",
            RuntimeError("EC private key is not available"),
            "enc-key",
            "iv",
            "enc-data",
            None,
            None,
            HTTPStatus.UNPROCESSABLE_ENTITY,
            "Failed to decrypt cluster authentication headers",
            None,
            id="private_key_not_configured",
        ),
        pytest.param(
            "raises 400 when x_encrypted_key header is missing",
            _MOCK_PRIVATE_KEY,
            "",
            "iv",
            "enc-data",
            None,
            None,
            HTTPStatus.BAD_REQUEST,
            "Missing required encrypted headers",
            None,
            id="missing_encrypted_key",
        ),
        pytest.param(
            "raises 400 when x_client_iv header is missing",
            _MOCK_PRIVATE_KEY,
            "enc-key",
            "",
            "enc-data",
            None,
            None,
            HTTPStatus.BAD_REQUEST,
            "Missing required encrypted headers",
            None,
            id="missing_client_iv",
        ),
        pytest.param(
            "raises 400 when x_target_cluster_encrypted header is missing",
            _MOCK_PRIVATE_KEY,
            "enc-key",
            "iv",
            "",
            None,
            None,
            HTTPStatus.BAD_REQUEST,
            "Missing required encrypted headers",
            None,
            id="missing_target_cluster_encrypted",
        ),
        pytest.param(
            "raises 400 when decryption raises a ValueError",
            _MOCK_PRIVATE_KEY,
            "enc-key",
            "iv",
            "enc-data",
            ValueError("Client public key not found: session-123"),
            None,
            HTTPStatus.BAD_REQUEST,
            "Client public key not found: session-123",
            None,
            id="decrypt_raises_value_error",
        ),
        pytest.param(
            "raises 422 when decryption raises a generic exception",
            _MOCK_PRIVATE_KEY,
            "enc-key",
            "iv",
            "enc-data",
            Exception("unexpected failure"),
            None,
            HTTPStatus.UNPROCESSABLE_ENTITY,
            "Failed to decrypt cluster authentication headers",
            None,
            id="decrypt_raises_exception",
        ),
        pytest.param(
            "re-raises HTTPException from decryption unchanged",
            _MOCK_PRIVATE_KEY,
            "enc-key",
            "iv",
            "enc-data",
            HTTPException(status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail="upstream error"),
            None,
            HTTPStatus.SERVICE_UNAVAILABLE,
            "upstream error",
            None,
            id="decrypt_raises_http_exception",
        ),
    ],
)
async def test_get_k8s_auth_headers_from_encrypted_payload(
    monkeypatch: pytest.MonkeyPatch,
    description: str,
    private_key_b64: object,
    x_encrypted_key: str,
    x_client_iv: str,
    x_target_cluster_encrypted: str,
    decrypt_effect: Exception | None,
    decrypt_return: bytes | None,
    expected_status: HTTPStatus | None,
    expected_detail_fragment: str | None,
    expected_fields: dict | None,
):
    # Given:
    mock_key_store = Mock()
    if isinstance(private_key_b64, Exception):
        mock_key_store.get_private_key.side_effect = private_key_b64  # gitleaks:allow
    else:
        mock_key_store.get_private_key.return_value = private_key_b64  # gitleaks:allow
    monkeypatch.setattr("routers.common.KeyStore", Mock(return_value=mock_key_store))

    mock_encryption_instance = Mock()
    mock_encryption_instance.decrypt = AsyncMock(side_effect=decrypt_effect, return_value=decrypt_return)
    monkeypatch.setattr("routers.common.Encryption", Mock(return_value=mock_encryption_instance))

    mock_cache = AsyncMock(spec=IEncryptionCache)

    # When / Then:
    if expected_status is not None:
        with pytest.raises(HTTPException) as exc_info:
            await get_k8s_auth_headers_from_encrypted_payload(
                x_encrypted_key,
                x_client_iv,
                "session-123",
                x_target_cluster_encrypted,
                mock_cache,
            )
        assert exc_info.value.status_code == expected_status, description
        if expected_detail_fragment:
            assert expected_detail_fragment in exc_info.value.detail, description
    else:
        result = await get_k8s_auth_headers_from_encrypted_payload(
            x_encrypted_key,
            x_client_iv,
            "session-123",
            x_target_cluster_encrypted,
            mock_cache,
        )
        assert isinstance(result, K8sAuthHeaders), description
        for field, value in (expected_fields or {}).items():
            assert getattr(result, field) == value, f"{description}: field {field}"
