from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from routers.common import API_PREFIX
from services.encryption import decode_client_public_key
from services.encryption_cache import EncryptionCache, get_encryption_cache
from services.key_store import KeyStore
from utils.logging import get_logger
from utils.utils import create_session_id

logger = get_logger(__name__)


class PublicKeyRequest(BaseModel):
    """Request model for storing a client public key for a session."""

    # Retain the request-size bound, then validate the P-521 wire format used by ECDH.
    public_key: str = Field(..., min_length=1, max_length=512, description="Client public key")

    @field_validator("public_key")
    @classmethod
    def validate_public_key(cls, value: str) -> str:
        """Reject invalid keys before generating a session or persisting data in Redis."""
        decode_client_public_key(value)
        return value


class PublicKeyResponse(BaseModel):
    """Response model for public key initialization endpoint."""

    session_id: str
    companion_public_key: str


router = APIRouter(
    prefix=API_PREFIX,
    tags=["encryption"],
)


@router.post("/public-key", response_model=PublicKeyResponse)
async def init_public_key(
    request: Annotated[PublicKeyRequest, Body()],
    encryption_cache: Annotated[EncryptionCache, Depends(get_encryption_cache)],
) -> PublicKeyResponse:
    """Initialize a key exchange session by storing client public key in Redis."""

    companion_public_key = KeyStore().get_public_key_str()

    session_id = create_session_id()

    try:
        await encryption_cache.save_client_public_key(session_id=session_id, public_key=request.public_key)
    except Exception as e:
        logger.exception("Failed to persist client public key in Redis")
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail="Failed to initialize public key exchange session",
        ) from e

    return PublicKeyResponse(
        session_id=session_id,
        companion_public_key=companion_public_key,
    )
