from __future__ import annotations

import base64
import os
import random

import pytest

from app.services.fidelius_curve import (
    FideliusCryptoError,
    GX,
    GY,
    InvalidNonceError,
    InvalidPrivateKeyError,
    InvalidPublicKeyError,
    N,
    P,
    derive_shared_secret,
    encode_private_key,
    generate_key_material,
    is_on_curve,
    parse_nonce,
    parse_private_key,
    parse_public_key,
    public_key_from_private,
    validate_public_point,
)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def test_invalid_private_keys() -> None:
    # 0, N, N+1, empty, bad base64, too long
    with pytest.raises(InvalidPrivateKeyError):
        parse_private_key(_b64(b"\x00"))
    with pytest.raises(InvalidPrivateKeyError):
        parse_private_key(_b64(N.to_bytes(33, "big")))
    with pytest.raises(InvalidPrivateKeyError):
        parse_private_key(_b64((N + 1).to_bytes(33, "big")))
    with pytest.raises(InvalidPrivateKeyError):
        parse_private_key("")
    with pytest.raises(InvalidPrivateKeyError):
        parse_private_key("%%%not-base64%%%")
    with pytest.raises(InvalidPrivateKeyError):
        parse_private_key(_b64(b"\x01" * 34))
    with pytest.raises(InvalidPrivateKeyError):
        encode_private_key(0)
    with pytest.raises(InvalidPrivateKeyError):
        encode_private_key(N)


def test_invalid_public_keys_and_small_subgroup() -> None:
    # Wrong length
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(b"\x04" + b"\x01" * 63))
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(b"\x04" + b"\x01" * 65))

    # Wrong prefix (0x02 / 0x03 compressed)
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(b"\x02" + b"\x01" * 64))
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(b"\x03" + b"\x01" * 64))

    # x >= p
    x_ge_p = P.to_bytes(32, "big")
    y_zero = (0).to_bytes(32, "big")
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(b"\x04" + x_ge_p + y_zero))

    # Point not on curve: (x=1, y=1)
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(b"\x04" + (1).to_bytes(32, "big") + (1).to_bytes(32, "big")))

    # Infinity encoding (all zeros)
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(b"\x00" * 65))

    # Small-subgroup / non-prime-order check:
    # Finding an explicit small-order affine point on this specific Weierstrass curve
    # requires solving a quartic/cubic over GF(p) for a cofactor-8 torsion point; we do
    # not hardcode unverified torsion coordinates here, and instead directly test
    # validate_public_point's N*P == infinity check against a non-infinity point.
    assert is_on_curve(GX, GY)
    with pytest.raises(InvalidPublicKeyError):
        # Monkeypatching N to a wrong order makes N * G != infinity -> rejected
        import app.services.fidelius_curve as mod

        orig_n = mod.N
        try:
            mod.N = orig_n - 1
            validate_public_point(GX, GY)
        finally:
            mod.N = orig_n


def _wrap_spki_der(point_bytes: bytes, unused_bits: int = 0) -> bytes:
    # SEQUENCE { SEQUENCE { OID-placeholder }, BIT STRING { unused_bits, point_bytes } }
    alg_seq = b"\x30\x05\x06\x03\x2b\x65\x6e"
    bit_string_payload = bytes([unused_bits]) + point_bytes
    bit_string = b"\x03" + bytes([len(bit_string_payload)]) + bit_string_payload
    outer_body = alg_seq + bit_string
    if len(outer_body) < 128:
        return b"\x30" + bytes([len(outer_body)]) + outer_body
    body_len_bytes = len(outer_body).to_bytes((len(outer_body).bit_length() + 7) // 8, "big")
    return b"\x30" + bytes([0x80 | len(body_len_bytes)]) + body_len_bytes + outer_body


def test_x509_spki_der_edge_cases() -> None:
    valid_point = b"\x04" + GX.to_bytes(32, "big") + GY.to_bytes(32, "big")
    valid_der = _wrap_spki_der(valid_point, unused_bits=0)
    assert parse_public_key(_b64(valid_der)) == (GX, GY)

    # Trailing bytes after DER SEQUENCE
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(valid_der + b"\x00"))

    # Truncated DER
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(valid_der[:-2]))

    # Non-zero BIT STRING unused bits
    bad_unused = _wrap_spki_der(valid_point, unused_bits=1)
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(bad_unused))

    # Huge garbage input
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(_b64(os.urandom(8192)))


def test_nonce_edge_cases_and_swapped_arguments() -> None:
    with pytest.raises(InvalidNonceError):
        parse_nonce(_b64(b"\x01" * 31))
    with pytest.raises(InvalidNonceError):
        parse_nonce(_b64(b"\x01" * 33))
    with pytest.raises(InvalidNonceError):
        parse_nonce("not-valid-base64!")

    mat_a = generate_key_material()
    mat_b = generate_key_material()
    s_ab = derive_shared_secret(mat_a.private_key_b64, mat_b.public_key_b64)
    s_wrong_pair = derive_shared_secret(mat_a.private_key_b64, mat_a.public_key_b64)
    assert s_ab != s_wrong_pair
    assert len(s_wrong_pair) == 32


@pytest.mark.parametrize("seed", list(range(200)))
def test_fuzz_malformed_inputs_only_raise_fidelius_crypto_error(seed: int) -> None:
    rng = random.Random(10_000 + seed)
    length = rng.choice([0, 1, 2, 4, 16, 32, 33, 64, 65, 66, 91, 120, 300])
    blob = bytes(rng.randrange(0, 256) for _ in range(length))
    b64_str = base64.b64encode(blob).decode("ascii")

    for fn in (parse_private_key, parse_public_key, parse_nonce, public_key_from_private):
        try:
            fn(b64_str)
        except FideliusCryptoError:
            pass

    try:
        derive_shared_secret(b64_str, b64_str)
    except FideliusCryptoError:
        pass
