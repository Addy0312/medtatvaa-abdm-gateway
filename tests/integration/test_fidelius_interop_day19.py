from __future__ import annotations

import base64
import random

import pytest
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.services.fidelius_curve import (
    GX,
    MONTGOMERY_A,
    N,
    P,
    derive_shared_secret,
    encode_private_key,
    generate_key_material,
    is_on_curve,
    parse_nonce,
    parse_public_key,
    public_key_from_private,
)


def _clamp_scalar_25519(raw: bytes) -> int:
    # RFC 7748 clamping: clear bits 0, 1, 2 and bit 255; set bit 254.
    b = bytearray(raw[:32])
    b[0] &= ~0x07
    b[31] &= 0x7F
    b[31] |= 0x40
    return int.from_bytes(bytes(b), byteorder="little")


def _inv3_mod_p() -> int:
    return pow(3, -1, P)


def _montgomery_u_to_weierstrass_x(u: int) -> int:
    # Birational map: x_w = u + A_m / 3 (mod p)
    return (u + MONTGOMERY_A * _inv3_mod_p()) % P


def _weierstrass_x_to_montgomery_u(xw: int) -> int:
    # Inverse shift: u = x_w - A_m / 3 (mod p)
    return (xw - MONTGOMERY_A * _inv3_mod_p()) % P


def test_birational_oracle_25_clamped_scalars_against_rfc7748_x25519() -> None:
    rng = random.Random(2026_12_05)
    inv3 = _inv3_mod_p()

    # Verify generator G maps to Montgomery u = 9
    assert _weierstrass_x_to_montgomery_u(GX) == 9

    for _ in range(25):
        raw_a = bytes(rng.randrange(0, 256) for _ in range(32))
        raw_b = bytes(rng.randrange(0, 256) for _ in range(32))

        k_a = _clamp_scalar_25519(raw_a)
        k_b = _clamp_scalar_25519(raw_b)

        # Because G has order N, k * G == (k mod N) * G on the curve.
        d_a = k_a % N
        d_b = k_b % N
        assert 1 <= d_a < N
        assert 1 <= d_b < N

        # RFC 7748 X25519 public key u_b (little-endian bytes -> int)
        x_priv_a = x25519.X25519PrivateKey.from_private_bytes(k_a.to_bytes(32, "little"))
        x_priv_b = x25519.X25519PrivateKey.from_private_bytes(k_b.to_bytes(32, "little"))
        x_pub_b_raw = x_priv_b.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        u_pub_b = int.from_bytes(x_pub_b_raw, "little")

        # Our Weierstrass public key for d_b = k_b mod N
        b_priv_b64 = encode_private_key(d_b)
        b_pub_b64 = public_key_from_private(b_priv_b64)
        w_pub_b_x, _ = parse_public_key(b_pub_b64)
        assert w_pub_b_x == (u_pub_b + MONTGOMERY_A * inv3) % P

        # ECDH oracle: X25519 shared u (little-endian) mapped with + A_m * inv(3) mod p
        # equals our big-endian 32-byte shared secret X coordinate.
        x_shared_u_le = x_priv_a.exchange(x25519.X25519PublicKey.from_public_bytes(x_pub_b_raw))
        u_shared = int.from_bytes(x_shared_u_le, "little")
        expected_w_shared_x = (u_shared + MONTGOMERY_A * inv3) % P

        a_priv_b64 = encode_private_key(d_a)
        w_shared_bytes = derive_shared_secret(a_priv_b64, b_pub_b64)
        w_shared_x = int.from_bytes(w_shared_bytes, "big")
        assert w_shared_x == expected_w_shared_x


def test_eka_care_abdm_ecdh_interop_if_installed() -> None:
    abdm_ecdh = pytest.importorskip("abdm_ecdh")
    from abdm_ecdh.utils import compute_shared_secret as abdm_compute_shared_secret

    mat = abdm_ecdh.generate_key_material()
    derived_pub = public_key_from_private(mat.private_key)
    assert derived_pub == mat.public_key

    parsed_x509 = parse_public_key(mat.x509_public_key)
    expected_point = parse_public_key(mat.public_key)
    assert parsed_x509 == expected_point
    assert is_on_curve(parsed_x509[0], parsed_x509[1])

    local_mat = generate_key_material()
    our_secret = derive_shared_secret(local_mat.private_key_b64, mat.public_key)
    peer_secret_b64 = abdm_compute_shared_secret(mat.private_key, local_mat.public_key_b64)
    peer_secret = base64.b64decode(peer_secret_b64)
    assert len(peer_secret) == 32
    assert our_secret == peer_secret


def test_hip_hiu_ecdh_and_nonce_xor_simulation() -> None:
    hiu = generate_key_material()
    hip = generate_key_material()

    hiu_secret = derive_shared_secret(hiu.private_key_b64, hip.public_key_b64)
    hip_secret = derive_shared_secret(hip.private_key_b64, hiu.public_key_b64)

    assert len(hiu_secret) == 32
    assert hiu_secret == hip_secret

    hiu_nonce = parse_nonce(hiu.nonce_b64)
    hip_nonce = parse_nonce(hip.nonce_b64)
    xor_nonce = bytes(a ^ b for a, b in zip(hiu_nonce, hip_nonce))
    assert len(xor_nonce) == 32
    salt_20 = xor_nonce[:20]
    iv_12 = xor_nonce[20:]
    assert len(salt_20) == 20
    assert len(iv_12) == 12
    assert base64.b64encode(xor_nonce)
