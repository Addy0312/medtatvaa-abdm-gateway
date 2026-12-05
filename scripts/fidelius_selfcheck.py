from __future__ import annotations

import random
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.services.fidelius_crypto import (
    FideliusDecryptionError,
    decrypt_data,
    encrypt_for_receiver,
)
from app.services.fidelius_curve import (
    MONTGOMERY_A,
    N,
    P,
    derive_shared_secret,
    encode_private_key,
    generate_key_material,
    parse_nonce,
    parse_public_key,
    public_key_from_private,
)


def _clamp_scalar_25519(raw: bytes) -> int:
    b = bytearray(raw[:32])
    b[0] &= ~0x07
    b[31] &= 0x7F
    b[31] |= 0x40
    return int.from_bytes(bytes(b), byteorder="little")


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> int:
    try:
        # 1. Keygen check
        hiu = generate_key_material()
        hip = generate_key_material()
        _check(len(parse_nonce(hiu.nonce_b64)) == 32, "HIU nonce length != 32")
        _check(len(parse_nonce(hip.nonce_b64)) == 32, "HIP nonce length != 32")
        _check(public_key_from_private(hiu.private_key_b64) == hiu.public_key_b64, "HIU pubkey mismatch")
        _check(public_key_from_private(hip.private_key_b64) == hip.public_key_b64, "HIP pubkey mismatch")
        parse_public_key(hiu.public_key_b64)
        parse_public_key(hip.public_key_b64)

        # 2. ECDH handshake check
        s_hiu = derive_shared_secret(hiu.private_key_b64, hip.public_key_b64)
        s_hip = derive_shared_secret(hip.private_key_b64, hiu.public_key_b64)
        _check(len(s_hiu) == 32, "Shared secret length != 32")
        _check(s_hiu == s_hip, "ECDH shared secret mismatch")

        # 3. 25 birational oracle checks vs RFC 7748 X25519
        rng = random.Random(42)
        inv3 = pow(3, -1, P)
        for _ in range(25):
            k_a = _clamp_scalar_25519(bytes(rng.randrange(0, 256) for _ in range(32)))
            k_b = _clamp_scalar_25519(bytes(rng.randrange(0, 256) for _ in range(32)))
            d_a = k_a % N
            d_b = k_b % N

            a_priv_b64 = encode_private_key(d_a)
            b_priv_b64 = encode_private_key(d_b)
            b_pub_b64 = public_key_from_private(b_priv_b64)

            x_priv_a = x25519.X25519PrivateKey.from_private_bytes(k_a.to_bytes(32, "little"))
            x_priv_b = x25519.X25519PrivateKey.from_private_bytes(k_b.to_bytes(32, "little"))
            x_pub_b_raw = x_priv_b.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
            u_pub_b = int.from_bytes(x_pub_b_raw, "little")
            w_pub_b_x, _ = parse_public_key(b_pub_b64)
            _check(w_pub_b_x == (u_pub_b + MONTGOMERY_A * inv3) % P, "Birational pubkey x-coord mismatch")

            u_shared = int.from_bytes(
                x_priv_a.exchange(x25519.X25519PublicKey.from_public_bytes(x_pub_b_raw)),
                "little",
            )
            w_x = int.from_bytes(derive_shared_secret(a_priv_b64, b_pub_b64), "big")
            _check(w_x == (u_shared + MONTGOMERY_A * inv3) % P, "Birational ECDH secret mismatch")

        # 4. Day 20 HKDF + AES-256-GCM encrypt/decrypt + tamper rejection check
        sample_json = '{"resourceType":"Bundle","type":"document","id":"selfcheck"}'
        enc = encrypt_for_receiver(sample_json, hiu.public_key_b64, hiu.nonce_b64)
        dec = decrypt_data(
            enc.encrypted_data_b64,
            hiu.private_key_b64,
            hiu.nonce_b64,
            enc.sender_public_key_b64,
            enc.sender_nonce_b64,
        )
        _check(dec == sample_json, "HKDF/AES-GCM round-trip mismatch")
        try:
            decrypt_data(
                enc.encrypted_data_b64,
                hip.private_key_b64,
                hiu.nonce_b64,
                enc.sender_public_key_b64,
                enc.sender_nonce_b64,
            )
            raise RuntimeError("Tampered/wrong-key decryption unexpectedly succeeded")
        except FideliusDecryptionError:
            pass

        print("PASS: fidelius_selfcheck (keygen=OK, handshake=OK, oracle_checks=25/25, aes_gcm=OK)")
        return 0
    except Exception as exc:
        print(f"FAIL: fidelius_selfcheck ({type(exc).__name__}: {exc})")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
