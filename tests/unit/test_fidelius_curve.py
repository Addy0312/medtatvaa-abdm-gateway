from __future__ import annotations

import base64
import random

from app.services.fidelius_curve import (
    FideliusKeyMaterial,
    GX,
    GY,
    N,
    derive_shared_secret,
    encode_private_key,
    encode_public_key,
    generate_key_material,
    is_on_curve,
    parse_nonce,
    parse_private_key,
    parse_public_key,
    public_key_from_private,
    scalar_multiply,
)


def test_generator_is_on_curve_and_order_n() -> None:
    assert is_on_curve(GX, GY) is True
    assert scalar_multiply(N, (GX, GY)) is None


def test_known_answer_vectors_derived_from_curve_arithmetic() -> None:
    # Known-answer vectors derived directly from the curve definition:
    # 1) d = 1 -> 1 * G = (GX, GY)
    d1_b64 = encode_private_key(1)
    assert parse_private_key(d1_b64) == 1
    assert public_key_from_private(d1_b64) == encode_public_key(GX, GY)

    # 2) d = 2 -> 2 * G computed via explicit point doubling of (GX, GY)
    two_g = scalar_multiply(2, (GX, GY))
    assert two_g is not None
    assert is_on_curve(two_g[0], two_g[1])
    d2_b64 = encode_private_key(2)
    assert public_key_from_private(d2_b64) == encode_public_key(two_g[0], two_g[1])

    # 3) ECDH with d_a = 3 and d_b = 7 -> shared x is x-coordinate of (3 * 7) * G = 21 * G
    expected_point = scalar_multiply(21, (GX, GY))
    assert expected_point is not None
    expected_shared = expected_point[0].to_bytes(32, "big")

    a_priv = encode_private_key(3)
    b_priv = encode_private_key(7)
    a_pub = public_key_from_private(a_priv)
    b_pub = public_key_from_private(b_priv)

    assert derive_shared_secret(a_priv, b_pub) == expected_shared
    assert derive_shared_secret(b_priv, a_pub) == expected_shared


def test_keygen_format_and_bigint_encoding() -> None:
    mat = generate_key_material()
    assert isinstance(mat, FideliusKeyMaterial)

    pub_raw = base64.b64decode(mat.public_key_b64)
    assert len(pub_raw) == 65
    assert pub_raw[0] == 0x04

    nonce_bytes = parse_nonce(mat.nonce_b64)
    assert len(nonce_bytes) == 32

    # Scalars whose minimal big-endian bytes have bit 7 of the top byte set (0x80)
    # must have a leading 0x00 byte prepended in Java BigInteger encoding.
    high_bit_scalars = [
        0x80,
        0xFF00,
        int.from_bytes(b"\x80" + b"\x00" * 30, "big"),
    ]
    for scalar in high_bit_scalars:
        assert 1 <= scalar < N
        encoded = encode_private_key(scalar)
        decoded = base64.b64decode(encoded)
        assert decoded[0] == 0x00
        assert decoded[1] & 0x80
        assert parse_private_key(encoded) == scalar

    # Scalars whose top byte has bit 7 clear do not get a leading 0x00 byte.
    low_bit_scalars = [1, 0x7F, 0x1234]
    for scalar in low_bit_scalars:
        encoded = encode_private_key(scalar)
        decoded = base64.b64decode(encoded)
        assert decoded[0] != 0x00
        assert not (decoded[0] & 0x80)
        assert parse_private_key(encoded) == scalar


def test_fifty_random_pairs_agree_and_are_32_bytes_and_deterministic() -> None:
    rng = random.Random(20261205)
    for _ in range(50):
        d_a = rng.randrange(1, N)
        d_b = rng.randrange(1, N)
        a_priv = encode_private_key(d_a)
        b_priv = encode_private_key(d_b)
        a_pub = public_key_from_private(a_priv)
        b_pub = public_key_from_private(b_priv)

        # Round-trip parse/encode
        px, py = parse_public_key(a_pub)
        assert encode_public_key(px, py) == a_pub

        s_ab_1 = derive_shared_secret(a_priv, b_pub)
        s_ab_2 = derive_shared_secret(a_priv, b_pub)
        s_ba = derive_shared_secret(b_priv, a_pub)

        assert len(s_ab_1) == 32
        assert s_ab_1 == s_ab_2
        assert s_ab_1 == s_ba


def test_repr_hides_private_key() -> None:
    mat = generate_key_material()
    rendered = repr(mat)
    assert mat.private_key_b64 not in rendered
    assert "<REDACTED>" in rendered
    assert mat.public_key_b64 in rendered
    assert mat.nonce_b64 in rendered
