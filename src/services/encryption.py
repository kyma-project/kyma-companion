"""
Generic ECDH + AES-256-GCM decryption service.

Wire formats expected by :py:meth:`Encryption.decrypt`:

* ``encrypted_key``:  base64(nonce[12B] ‖ AES-256-key ciphertext ‖ GCM-tag[16B])
  — the random AES-256 session key wrapped with the ECDH-derived shared key.
* ``iv``:             base64(nonce[12B])
  — GCM nonce used to encrypt the payload.
* ``encrypted_data``: base64(payload ciphertext ‖ GCM-tag[16B])
  — the actual data encrypted with the AES-256 session key.
"""

import base64
import binascii

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA384
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from services.encryption_cache import IEncryptionCache

_ECDH_CURVE = ec.SECP521R1()
_HKDF_INFO = b"ecdh-key-exchange"
_AES_GCM_NONCE_SIZE = 12


def _b64decode_strict(value: str, field_name: str) -> bytes:
    """Decode standard base64, accepting only the canonical encoding.

    Rejects non-alphabet characters, whitespace, incorrect or excess padding, and
    non-zero padding bits. Used for values that act as replay-protection
    identities (the IV), where lenient decoding would let different textual
    encodings map to the same bytes. Other encrypted fields keep lenient decoding
    for client compatibility; AES-GCM authenticates their decoded bytes.

    :raises ValueError: If *value* is not valid canonical base64.
    """
    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"Malformed base64 in {field_name}") from e
    # validate=True still accepts non-zero padding bits (e.g. "QR==" decodes like "QQ==").
    if base64.b64encode(decoded).decode("ascii") != value:
        raise ValueError(f"Malformed base64 in {field_name}")
    return decoded


def _decode_iv(iv_b64: str) -> bytes:
    """Decode and validate the 12-byte AES-GCM payload nonce."""
    iv = _b64decode_strict(iv_b64, "iv")
    if len(iv) != _AES_GCM_NONCE_SIZE:
        raise ValueError(f"IV must be {_AES_GCM_NONCE_SIZE} bytes, got {len(iv)}")
    return iv


class Encryption:
    """
    Generic ECDH + AES-256-GCM decryption service.
    """

    def __init__(self, private_key: EllipticCurvePrivateKey, encryption_cache: IEncryptionCache) -> None:
        """Load and validate the server EC private key.

        :param private_key: EC private key.
        :raises TypeError: If the key is not an EC private key.
        """
        if not isinstance(private_key, EllipticCurvePrivateKey):
            raise TypeError("private_key is not an EC private key")

        self._private_key: EllipticCurvePrivateKey = private_key
        self._encryption_cache = encryption_cache

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def decrypt(
        self,
        encrypted_key: str,
        iv: str,
        client_public_key_id: str,
        encrypted_data: str,
    ) -> bytes:
        """Decrypt an ECDH + AES-GCM encrypted payload.

        :param encrypted_key: base64(nonce[12B] ‖ wrapped-AES-key ‖ GCM-tag[16B])
        :param iv: base64-encoded 12-byte GCM nonce used to encrypt *encrypted_data*.
        :param client_public_key_id: Identifier used to resolve the client's
            ECDH public key (e.g. a session Id).
        :param encrypted_data: base64(payload ciphertext ‖ GCM-tag[16B])
        :returns: Decrypted data as a ``bytes``.
        :raises ValueError: If the session is unknown, an input is malformed, or
            the nonce was already used (replay).

        The nonce is recorded only after the payload has been authenticated by
        AES-GCM, so unauthenticated requests cannot create replay records.
        """
        client_public_key_b64 = await self._get_client_public_key(client_public_key_id)
        if not client_public_key_b64:
            raise ValueError(f"Client public key not found: {client_public_key_id}")
        iv_bytes = _decode_iv(iv)
        shared_key = self._derive_shared_key(client_public_key_b64)
        aes_key = self._decrypt_aes_key(encrypted_key, shared_key)
        plaintext = self._decrypt_data(encrypted_data, aes_key, iv)
        if not await self._encryption_cache.consume_nonce(client_public_key_id, iv_bytes):
            raise ValueError("Replay detected: nonce already used")
        return plaintext

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    async def _get_client_public_key(self, client_public_key_id: str) -> str | None:
        """Resolve the client's ECDH public key from the encryption cache."""
        return await self._encryption_cache.get_client_public_key(client_public_key_id)

    def _derive_shared_key(self, client_public_key_b64: str) -> bytes:
        """Perform ECDH and derive a 256-bit symmetric key via HKDF-SHA384.

        The client public key must be the raw uncompressed EC point
        (133 bytes for P-521), base64-encoded.
        """
        client_public_key = ec.EllipticCurvePublicKey.from_encoded_point(
            _ECDH_CURVE,
            base64.b64decode(client_public_key_b64),
        )
        shared_secret = self._private_key.exchange(ec.ECDH(), client_public_key)
        return HKDF(
            algorithm=SHA384(),
            length=32,  # For AES-256-GCM, which requires exactly a 32-byte (256-bit) key.
            salt=None,
            info=_HKDF_INFO,
        ).derive(shared_secret)

    def _decrypt_aes_key(self, encrypted_key_b64: str, shared_key: bytes) -> bytes:
        """Decrypt the AES-256 session key using the ECDH-derived shared key.

        Wire format after base64 decode::

            nonce[12B] ‖ ciphertext ‖ GCM-tag[16B]
        """
        # Lenient decoding (as before) on purpose: only the IV is a replay identity and is decoded strictly.
        raw = base64.b64decode(encrypted_key_b64)
        nonce = raw[:_AES_GCM_NONCE_SIZE]
        ciphertext_with_tag = raw[_AES_GCM_NONCE_SIZE:]
        return AESGCM(shared_key).decrypt(nonce, ciphertext_with_tag, None)

    def _decrypt_data(
        self,
        encrypted_data_b64: str,
        aes_key: bytes,
        iv_b64: str,
    ) -> bytes:
        """Decrypt the payload using AES-256-GCM and return parsed JSON.

        Wire format of *encrypted_data_b64* after base64 decode::

            ciphertext ‖ GCM-tag[16B]
        """
        iv = _decode_iv(iv_b64)
        # Lenient decoding (as before) on purpose: only the IV is a replay identity and is decoded strictly.
        ciphertext_with_tag = base64.b64decode(encrypted_data_b64)
        return AESGCM(aes_key).decrypt(iv, ciphertext_with_tag, None)
