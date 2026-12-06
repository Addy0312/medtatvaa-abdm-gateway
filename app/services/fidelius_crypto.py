"""ABDM Fidelius-compatible HKDF-SHA256 + AES-256-GCM encryption/decryption (Day 20).

Implements the NHA ABDM / Project Eka Fidelius symmetric derivation and AEAD layer
on top of Day 19's Weierstrass Curve25519 ECDH shared secret:
  1. shared_secret = ECDH(my_private_key, peer_public_key)  [32 bytes, big-endian x-coord]
  2. xor_nonce     = sender_nonce XOR receiver_nonce        [32 bytes]
  3. salt          = xor_nonce[0:20]                        [20 bytes]
  4. iv            = xor_nonce[20:32]                       [12 bytes, 96-bit GCM IV]
  5. aes_key       = HKDF-SHA256(ikm=shared_secret, salt=salt, info=b"", length=32)
  6. ciphertext    = AES-256-GCM(key=aes_key, iv=iv, plaintext, aad=None)  [ct || 16-byte tag]
  7. output        = Base64(ciphertext)
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.services.fidelius_curve import (
    FideliusCryptoError,
    NONCE_LEN,
    derive_shared_secret,
    generate_key_material,
    parse_nonce,
)

SALT_LEN = 20
IV_LEN = 12
AES_KEY_LEN = 32
GCM_TAG_LEN = 16
CRYPTO_ALG_ECDH = "ECDH"
CURVE_CURVE25519 = "Curve25519"


class FideliusEncryptionError(FideliusCryptoError):
    """Raised when Fidelius encryption fails due to invalid inputs."""


class FideliusDecryptionError(FideliusCryptoError):
    """Raised when Fidelius decryption or GCM authentication tag verification fails."""


@dataclass(frozen=True)
class FideliusEncryptedPayload:
    encrypted_data_b64: str
    sender_public_key_b64: str
    sender_nonce_b64: str
    crypto_alg: str = CRYPTO_ALG_ECDH
    curve: str = CURVE_CURVE25519


def xor_nonces(sender_nonce: bytes, receiver_nonce: bytes) -> bytes:
    """Compute the 32-byte XOR of sender and receiver nonces."""
    if not isinstance(sender_nonce, (bytes, bytearray)) or not isinstance(receiver_nonce, (bytes, bytearray)):
        raise FideliusEncryptionError("Nonces must be bytes.")
    if len(sender_nonce) != NONCE_LEN or len(receiver_nonce) != NONCE_LEN:
        raise FideliusEncryptionError(f"Both nonces must be exactly {NONCE_LEN} bytes.")
    return bytes(a ^ b for a, b in zip(sender_nonce, receiver_nonce))


def derive_aes_key_and_iv(
    shared_secret: bytes,
    sender_nonce: bytes,
    receiver_nonce: bytes,
) -> tuple[bytes, bytes]:
    """Derive 32-byte AES-256 key via HKDF-SHA256 and 12-byte GCM IV per Fidelius spec."""
    if not isinstance(shared_secret, (bytes, bytearray)) or len(shared_secret) != 32:
        raise FideliusEncryptionError("Shared secret must be exactly 32 bytes.")
    xored = xor_nonces(sender_nonce, receiver_nonce)
    if all(b == 0 for b in xored):
        raise FideliusEncryptionError("Sender and receiver nonces must not be identical (all-zero XOR).")
    salt = xored[:SALT_LEN]
    iv = xored[SALT_LEN : SALT_LEN + IV_LEN]
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=AES_KEY_LEN,
        salt=salt,
        info=b"",
    )
    aes_key = hkdf.derive(bytes(shared_secret))
    return aes_key, iv


def encrypt_bytes(
    plaintext: bytes,
    sender_private_key_b64: str,
    sender_nonce_b64: str,
    receiver_public_key_b64: str,
    receiver_nonce_b64: str,
) -> str:
    """Encrypt raw bytes using Fidelius ECDH + HKDF-SHA256 + AES-256-GCM; return base64."""
    if not isinstance(plaintext, (bytes, bytearray)):
        raise FideliusEncryptionError("Plaintext must be bytes.")
    shared_secret = derive_shared_secret(sender_private_key_b64, receiver_public_key_b64)
    sender_nonce = parse_nonce(sender_nonce_b64)
    receiver_nonce = parse_nonce(receiver_nonce_b64)
    aes_key, iv = derive_aes_key_and_iv(shared_secret, sender_nonce, receiver_nonce)
    ciphertext_with_tag = AESGCM(aes_key).encrypt(iv, bytes(plaintext), None)
    return base64.b64encode(ciphertext_with_tag).decode("ascii")


def encrypt_data(
    plaintext: str | bytes,
    sender_private_key_b64: str,
    sender_nonce_b64: str,
    receiver_public_key_b64: str,
    receiver_nonce_b64: str,
) -> str:
    """Encrypt a UTF-8 string or raw bytes and return base64 ciphertext+tag."""
    if isinstance(plaintext, str):
        raw = plaintext.encode("utf-8")
    elif isinstance(plaintext, (bytes, bytearray)):
        raw = bytes(plaintext)
    else:
        raise FideliusEncryptionError("Plaintext must be str or bytes.")
    return encrypt_bytes(
        plaintext=raw,
        sender_private_key_b64=sender_private_key_b64,
        sender_nonce_b64=sender_nonce_b64,
        receiver_public_key_b64=receiver_public_key_b64,
        receiver_nonce_b64=receiver_nonce_b64,
    )


def decrypt_bytes(
    encrypted_data_b64: str,
    receiver_private_key_b64: str,
    receiver_nonce_b64: str,
    sender_public_key_b64: str,
    sender_nonce_b64: str,
) -> bytes:
    """Decrypt a Fidelius base64 ciphertext+tag and return raw bytes."""
    if not isinstance(encrypted_data_b64, str) or not encrypted_data_b64:
        raise FideliusDecryptionError("Encrypted payload must be a non-empty base64 string.")
    if any(ch.isspace() for ch in encrypted_data_b64):
        raise FideliusDecryptionError("Encrypted payload must not contain whitespace.")
    try:
        raw_ct = base64.b64decode(encrypted_data_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise FideliusDecryptionError("Encrypted payload is not valid base64.") from exc

    if len(raw_ct) < GCM_TAG_LEN:
        raise FideliusDecryptionError(
            f"Encrypted payload too short ({len(raw_ct)} bytes); must be at least {GCM_TAG_LEN} bytes."
        )

    shared_secret = derive_shared_secret(receiver_private_key_b64, sender_public_key_b64)
    sender_nonce = parse_nonce(sender_nonce_b64)
    receiver_nonce = parse_nonce(receiver_nonce_b64)
    aes_key, iv = derive_aes_key_and_iv(shared_secret, sender_nonce, receiver_nonce)

    try:
        return AESGCM(aes_key).decrypt(iv, raw_ct, None)
    except InvalidTag as exc:
        raise FideliusDecryptionError("AES-256-GCM authentication tag verification failed.") from exc


def decrypt_data(
    encrypted_data_b64: str,
    receiver_private_key_b64: str,
    receiver_nonce_b64: str,
    sender_public_key_b64: str,
    sender_nonce_b64: str,
) -> str:
    """Decrypt a Fidelius base64 ciphertext+tag and return a UTF-8 string."""
    raw = decrypt_bytes(
        encrypted_data_b64=encrypted_data_b64,
        receiver_private_key_b64=receiver_private_key_b64,
        receiver_nonce_b64=receiver_nonce_b64,
        sender_public_key_b64=sender_public_key_b64,
        sender_nonce_b64=sender_nonce_b64,
    )
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FideliusDecryptionError("Decrypted bytes are not valid UTF-8.") from exc


def encrypt_for_receiver(
    plaintext: str | bytes,
    receiver_public_key_b64: str,
    receiver_nonce_b64: str,
) -> FideliusEncryptedPayload:
    """Generate fresh ephemeral sender key material and encrypt payload for the receiver (HIU)."""
    sender_keys = generate_key_material()
    encrypted_b64 = encrypt_data(
        plaintext=plaintext,
        sender_private_key_b64=sender_keys.private_key_b64,
        sender_nonce_b64=sender_keys.nonce_b64,
        receiver_public_key_b64=receiver_public_key_b64,
        receiver_nonce_b64=receiver_nonce_b64,
    )
    return FideliusEncryptedPayload(
        encrypted_data_b64=encrypted_b64,
        sender_public_key_b64=sender_keys.public_key_b64,
        sender_nonce_b64=sender_keys.nonce_b64,
    )
