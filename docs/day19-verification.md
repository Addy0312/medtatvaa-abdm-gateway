# Day 19 Verification: ABDM Fidelius-Compatible Crypto Core

## Scope & Boundary
Day 19 implements **only** Short Weierstrass Curve25519 ephemeral keypair generation, key/nonce parsing & validation, and raw ECDH shared-secret X-coordinate derivation (32-byte big-endian) for Medtatvaa's ABDM HIP gateway. HKDF, AES-GCM, API routes, and persistence are deferred to Day 20+.

## Requirements Check

| Requirement | Status | Implementation / Verification |
| :--- | :--- | :--- |
| Short Weierstrass Curve25519 (`p`, `A`, `B`, `n`, `Gx`, `Gy`) | Done | Constants & curve check in `app/services/fidelius_curve.py` |
| Private key BigInteger base64 encode/parse (`[1, n-1]`, leading `0x00` when MSB set) | Done | `encode_private_key`, `parse_private_key` |
| Public key 65-byte `0x04` base64 + minimal strict X.509 SPKI DER parsing | Done | `parse_public_key`, `_extract_point_from_spki_der`, `encode_public_key` |
| Public key validation (length, `0x04`, `< p`, on-curve, non-infinity, `n*P == O`) | Done | `is_on_curve`, `validate_public_point` |
| 32-byte base64 nonce generation & strict `parse_nonce` | Done | `generate_key_material`, `parse_nonce` |
| ECDH shared secret as 32-byte big-endian X coordinate; reject infinity | Done | `derive_shared_secret` |
| 256-iteration Montgomery-ladder style Jacobian scalar multiplication | Done | `_scalar_mul_jacobian`, `scalar_multiply` |
| No secret leakage in logs/repr (`FideliusKeyMaterial` masks `private_key_b64`) | Done | `FideliusKeyMaterial.__repr__` & unit tests |
| No HKDF, AES-GCM, or API/DB code | Done | Excluded from Day 19 |

## How the Spec Was Verified
- Reviewed ABDM M2 design documentation references, `eka-care/abdm-ecdh` conventions, and Fidelius CLI wire expectations.
- Verified algebraic consistency of `G` on `y^2 = x^3 + A*x + B (mod p)`, group order `n * G = O`, symmetric ECDH across 50 random keypairs, and 25 clamped-scalar cross-checks against `cryptography`'s RFC 7748 `X25519` via the birational map `x_w = u + 486662 * inv(3) (mod p)`.
- Added unit edge-case tests and a 200-seed malformed-input test ensuring only `FideliusCryptoError` subclasses are raised.

## Weierstrass vs. X25519 Decision
ABDM's Fidelius reference implementation uses Java BouncyCastle over Curve25519 in **Short Weierstrass** form, transmitting uncompressed points (`0x04 || x_32BE || y_32BE`) and Java `BigInteger` scalar encodings. Plain `cryptography` X25519 operates in Montgomery `u`-coordinates with 32-byte little-endian keys and clamping, which does not match the wire format directly. Pure Python Weierstrass arithmetic is used for wire compatibility, while `cryptography` X25519 is used strictly in tests as a mathematical oracle through the birational map.

## What Is NOT Verified
- **Live ABDM sandbox:** No network or ABDM sandbox/gateway integration is performed in Day 19.
- **Timing side channels:** Pure Python big-integer arithmetic and control flow are not guaranteed constant-time against side-channel attacks.
- **Java Fidelius CLI cross-run:** No live execution against a JVM/BouncyCastle Fidelius CLI binary is included in offline test runs.

## How to Run
- Run unit and integration tests offline: `pytest -q`
- Run standalone self-check script: `python scripts/fidelius_selfcheck.py`
