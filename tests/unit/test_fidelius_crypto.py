"""Unit and edge-case tests for Day 20 Fidelius HKDF-SHA256 + AES-256-GCM encryption."""

from __future__ import annotations

import base64
import json
import os

import pytest

from app.services.fidelius_crypto import (
    AES_KEY_LEN,
    IV_LEN,
    FideliusDecryptionError,
    FideliusEncryptionError,
    decrypt_bytes,
    decrypt_data,
    derive_aes_key_and_iv,
    encrypt_bytes,
    encrypt_data,
    encrypt_for_receiver,
    xor_nonces,
)
from app.services.fidelius_curve import (
    InvalidNonceError,
    InvalidPrivateKeyError,
    InvalidPublicKeyError,
    generate_key_material,
    parse_nonce,
)


def test_xor_nonces_symmetry_and_validation():
    n1 = os.urandom(32)
    n2 = os.urandom(32)
    assert xor_nonces(n1, n2) == xor_nonces(n2, n1)
    assert xor_nonces(n1, n1) == b"\x00" * 32

    with pytest.raises(FideliusEncryptionError):
        xor_nonces(b"short", n2)
    with pytest.raises(FideliusEncryptionError):
        xor_nonces("not-bytes", n2)  # type: ignore[arg-type]


def test_derive_aes_key_and_iv_properties():
    secret = os.urandom(32)
    n1 = os.urandom(32)
    n2 = os.urandom(32)
    key1, iv1 = derive_aes_key_and_iv(secret, n1, n2)
    key2, iv2 = derive_aes_key_and_iv(secret, n2, n1)
    assert len(key1) == AES_KEY_LEN
    assert len(iv1) == IV_LEN
    assert key1 == key2
    assert iv1 == iv2

    with pytest.raises(FideliusEncryptionError):
        derive_aes_key_and_iv(b"short", n1, n2)


def test_encrypt_decrypt_roundtrip_fhir_json_and_unicode():
    hiu = generate_key_material()
    hip = generate_key_material()

    fhir_payload = json.dumps(
        {
            "resourceType": "Bundle",
            "type": "document",
            "note": "Ultrasound Abdomen — नॉर्मल रिपोर्ट — தமிழ்",
            "findings": "Liver and kidneys appear normal." * 50,
        },
        ensure_ascii=False,
    )

    encrypted_b64 = encrypt_data(
        plaintext=fhir_payload,
        sender_private_key_b64=hip.private_key_b64,
        sender_nonce_b64=hip.nonce_b64,
        receiver_public_key_b64=hiu.public_key_b64,
        receiver_nonce_b64=hiu.nonce_b64,
    )
    assert isinstance(encrypted_b64, str)
    assert fhir_payload not in encrypted_b64

    decrypted = decrypt_data(
        encrypted_data_b64=encrypted_b64,
        receiver_private_key_b64=hiu.private_key_b64,
        receiver_nonce_b64=hiu.nonce_b64,
        sender_public_key_b64=hip.public_key_b64,
        sender_nonce_b64=hip.nonce_b64,
    )
    assert decrypted == fhir_payload


def test_encrypt_for_receiver_ephemeral_roundtrip():
    hiu = generate_key_material()
    envelope = encrypt_for_receiver(
        plaintext='{"resourceType":"Bundle","id":"b-1"}',
        receiver_public_key_b64=hiu.public_key_b64,
        receiver_nonce_b64=hiu.nonce_b64,
    )
    assert envelope.crypto_alg == "ECDH"
    assert envelope.curve == "Curve25519"
    assert len(parse_nonce(envelope.sender_nonce_b64)) == 32

    decrypted = decrypt_data(
        encrypted_data_b64=envelope.encrypted_data_b64,
        receiver_private_key_b64=hiu.private_key_b64,
        receiver_nonce_b64=hiu.nonce_b64,
        sender_public_key_b64=envelope.sender_public_key_b64,
        sender_nonce_b64=envelope.sender_nonce_b64,
    )
    assert decrypted == '{"resourceType":"Bundle","id":"b-1"}'


def test_empty_plaintext_and_binary_roundtrip():
    hiu = generate_key_material()
    hip = generate_key_material()

    ct_empty = encrypt_data("", hip.private_key_b64, hip.nonce_b64, hiu.public_key_b64, hiu.nonce_b64)
    assert len(base64.b64decode(ct_empty)) == 16  # GCM tag only
    assert decrypt_data(ct_empty, hiu.private_key_b64, hiu.nonce_b64, hip.public_key_b64, hip.nonce_b64) == ""

    raw_bin = b"\x00\xff\xfe\x80\x81binary-pdf-bytes"
    ct_bin = encrypt_bytes(raw_bin, hip.private_key_b64, hip.nonce_b64, hiu.public_key_b64, hiu.nonce_b64)
    assert decrypt_bytes(ct_bin, hiu.private_key_b64, hiu.nonce_b64, hip.public_key_b64, hip.nonce_b64) == raw_bin
    with pytest.raises(FideliusDecryptionError):
        decrypt_data(ct_bin, hiu.private_key_b64, hiu.nonce_b64, hip.public_key_b64, hip.nonce_b64)


def test_tampered_ciphertext_tag_wrong_key_and_wrong_nonce_fail():
    hiu = generate_key_material()
    hip = generate_key_material()
    other = generate_key_material()

    ct_b64 = encrypt_data(
        "sensitive clinical report",
        hip.private_key_b64,
        hip.nonce_b64,
        hiu.public_key_b64,
        hiu.nonce_b64,
    )
    raw = bytearray(base64.b64decode(ct_b64))

    # Flip bit in ciphertext body
    tampered_body = bytearray(raw)
    tampered_body[0] ^= 0x01
    with pytest.raises(FideliusDecryptionError):
        decrypt_data(
            base64.b64encode(bytes(tampered_body)).decode("ascii"),
            hiu.private_key_b64,
            hiu.nonce_b64,
            hip.public_key_b64,
            hip.nonce_b64,
        )

    # Flip bit in GCM tag (last byte)
    tampered_tag = bytearray(raw)
    tampered_tag[-1] ^= 0x80
    with pytest.raises(FideliusDecryptionError):
        decrypt_data(
            base64.b64encode(bytes(tampered_tag)).decode("ascii"),
            hiu.private_key_b64,
            hiu.nonce_b64,
            hip.public_key_b64,
            hip.nonce_b64,
        )

    # Wrong receiver private key
    with pytest.raises(FideliusDecryptionError):
        decrypt_data(ct_b64, other.private_key_b64, hiu.nonce_b64, hip.public_key_b64, hip.nonce_b64)

    # Wrong nonce
    with pytest.raises(FideliusDecryptionError):
        decrypt_data(ct_b64, hiu.private_key_b64, other.nonce_b64, hip.public_key_b64, hip.nonce_b64)


def test_invalid_inputs_raise_clean_errors():
    hiu = generate_key_material()
    hip = generate_key_material()

    with pytest.raises(FideliusEncryptionError):
        encrypt_data(12345, hip.private_key_b64, hip.nonce_b64, hiu.public_key_b64, hiu.nonce_b64)  # type: ignore[arg-type]

    for bad_ct in ("", "   ", "not!valid!base64", "abc\ndef", base64.b64encode(b"short").decode("ascii")):
        with pytest.raises(FideliusDecryptionError):
            decrypt_data(bad_ct, hiu.private_key_b64, hiu.nonce_b64, hip.public_key_b64, hip.nonce_b64)

    with pytest.raises(InvalidPublicKeyError):
        encrypt_data("ok", hip.private_key_b64, hip.nonce_b64, "invalid-pub", hiu.nonce_b64)

    with pytest.raises(InvalidPrivateKeyError):
        encrypt_data("ok", "invalid-priv", hip.nonce_b64, hiu.public_key_b64, hiu.nonce_b64)

    with pytest.raises(InvalidNonceError):
        encrypt_data("ok", hip.private_key_b64, "short", hiu.public_key_b64, hiu.nonce_b64)
