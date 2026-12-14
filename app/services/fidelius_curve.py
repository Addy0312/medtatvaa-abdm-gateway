from __future__ import annotations

import base64
import binascii
import secrets
from dataclasses import dataclass

# Curve25519 in Short Weierstrass form: y^2 = x^3 + A*x + B (mod p)
# Verified against ABDM M2 design docs, eka-care/abdm-ecdh, and Fidelius CLI.
P: int = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFED
A: int = 0x2AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA984914A144
B: int = 0x7B425ED097B425ED097B425ED097B425ED097B425ED097B4260B5E9C7710C864
N: int = 0x1000000000000000000000000000000014DEF9DEA2F79CD65812631A5CF5D3ED
GX: int = 0x2AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAD245A
GY: int = 0x20AE19A1B8A086B4E01EDD2C7748D14C923D4D7E6D7C61B229E9C5A27ECED3D9
COFACTOR: int = 8

# Associated Montgomery curve parameter A_m for birational equivalence checks
MONTGOMERY_A: int = 486662

UNCOMPRESSED_POINT_PREFIX: int = 0x04
UNCOMPRESSED_POINT_LEN: int = 65
COORD_LEN: int = 32
NONCE_LEN: int = 32
MAX_DER_INPUT_LEN: int = 4096

AffinePoint = tuple[int, int]
JacobianPoint = tuple[int, int, int]
JACOBIAN_INFINITY: JacobianPoint = (1, 1, 0)


class FideliusCryptoError(Exception):
    """Base exception for ABDM Fidelius Curve25519 cryptographic operations."""


class InvalidPrivateKeyError(FideliusCryptoError):
    """Raised when a private key is malformed, out of range, or invalid."""


class InvalidPublicKeyError(FideliusCryptoError):
    """Raised when a public key is malformed, off-curve, or in a small subgroup."""


class InvalidNonceError(FideliusCryptoError):
    """Raised when a nonce cannot be decoded or is not 32 bytes."""


class SharedSecretError(FideliusCryptoError):
    """Raised when ECDH shared secret derivation fails or yields infinity."""


@dataclass(frozen=True)
class FideliusKeyMaterial:
    """Ephemeral Curve25519 key material and nonce for an ABDM Fidelius session.

    Note: `repr` intentionally masks `private_key_b64` so private key material
    is never exposed in logs, tracebacks, or debug output.
    """

    private_key_b64: str
    public_key_b64: str
    nonce_b64: str

    def __repr__(self) -> str:
        return (
            f"FideliusKeyMaterial(private_key_b64='<REDACTED>', "
            f"public_key_b64={self.public_key_b64!r}, "
            f"nonce_b64={self.nonce_b64!r})"
        )


def _decode_strict_base64(
    value: str,
    exc_cls: type[FideliusCryptoError],
    label: str,
) -> bytes:
    if not isinstance(value, str) or not value:
        raise exc_cls(f"{label} must be a non-empty base64 string.")
    # Reject whitespace or extraneous padding ambiguity
    if any(ch.isspace() for ch in value):
        raise exc_cls(f"{label} must not contain whitespace.")
    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise exc_cls(f"{label} is not valid base64.") from exc
    if not decoded:
        raise exc_cls(f"{label} decoded to empty bytes.")
    return decoded


def encode_private_key(d: int) -> str:
    """Encode an integer scalar d in [1, N-1] as Java BigInteger base64.

    Java's BigInteger.toByteArray() outputs minimal big-endian two's-complement
    bytes, prepending a leading 0x00 byte when the most significant bit of the
    magnitude is 1 so the value remains positive.
    """
    if isinstance(d, bool) or not isinstance(d, int) or d < 1 or d >= N:
        raise InvalidPrivateKeyError("Private key scalar must be an integer in [1, N - 1].")
    byte_len = (d.bit_length() + 7) // 8
    raw = d.to_bytes(byte_len, byteorder="big")
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return base64.b64encode(raw).decode("ascii")


def parse_private_key(b64: str) -> int:
    """Parse a base64-encoded private key scalar and validate 1 <= d < N."""
    raw = _decode_strict_base64(b64, InvalidPrivateKeyError, "Private key")
    # Accept BigInteger byte arrays with or without leading 0x00, up to 33 bytes
    if len(raw) > 33:
        raise InvalidPrivateKeyError("Private key byte representation exceeds 33 bytes.")
    if len(raw) == 33 and raw[0] != 0x00:
        raise InvalidPrivateKeyError("33-byte private key must have leading 0x00.")
    d = int.from_bytes(raw, byteorder="big")
    if d <= 0 or d >= N:
        raise InvalidPrivateKeyError("Private key scalar must be in [1, N - 1].")
    return d


def is_on_curve(x: int, y: int) -> bool:
    """Return True iff (x, y) is a valid affine point on the Weierstrass curve."""
    if isinstance(x, bool) or isinstance(y, bool) or not (isinstance(x, int) and isinstance(y, int)):
        return False
    if x < 0 or x >= P or y < 0 or y >= P:
        return False
    lhs = (y * y) % P
    rhs = (pow(x, 3, P) + A * x + B) % P
    return lhs == rhs


def _der_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    enc = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(enc)]) + enc


def _der_tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(content)) + content


def _der_int(val: int) -> bytes:
    if val == 0:
        return _der_tlv(0x02, b"\x00")
    raw = val.to_bytes((val.bit_length() + 7) // 8, "big")
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return _der_tlv(0x02, raw)


def _build_curve25519_ec_params_der() -> bytes:
    """Explicit ASN.1 DER ECParameters for Weierstrass Curve25519 (BouncyCastle/Java Fidelius X509EncodedKeySpec)."""
    # OID 1.2.840.10045.1.1 (prime-field)
    oid_prime_field = _der_tlv(0x06, bytes([0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x01, 0x01]))
    field_id = _der_tlv(0x30, oid_prime_field + _der_int(P))
    curve = _der_tlv(
        0x30,
        _der_tlv(0x04, A.to_bytes(COORD_LEN, "big")) + _der_tlv(0x04, B.to_bytes(COORD_LEN, "big")),
    )
    base_pt = _der_tlv(
        0x04,
        bytes([UNCOMPRESSED_POINT_PREFIX]) + GX.to_bytes(COORD_LEN, "big") + GY.to_bytes(COORD_LEN, "big"),
    )
    return _der_tlv(0x30, _der_int(1) + field_id + curve + base_pt + _der_int(N) + _der_int(COFACTOR))


_OID_EC_PUBLIC_KEY = _der_tlv(0x06, bytes([0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x02, 0x01]))
_CURVE25519_ALG_ID_DER = _der_tlv(0x30, _OID_EC_PUBLIC_KEY + _build_curve25519_ec_params_der())


def encode_public_key_x509(x: int, y: int) -> str:
    """Encode an affine point (x, y) as base64 X.509 SubjectPublicKeyInfo DER (Java Fidelius compatible)."""
    if not is_on_curve(x, y):
        raise InvalidPublicKeyError("Cannot encode point that is not on Curve25519.")
    raw = bytes([UNCOMPRESSED_POINT_PREFIX]) + x.to_bytes(COORD_LEN, "big") + y.to_bytes(COORD_LEN, "big")
    bit_string = _der_tlv(0x03, b"\x00" + raw)
    spki = _der_tlv(0x30, _CURVE25519_ALG_ID_DER + bit_string)
    return base64.b64encode(spki).decode("ascii")


def encode_public_key(x: int, y: int) -> str:
    """Encode an affine point (x, y) as base64 of the 65-byte 0x04 || x || y point."""
    if not is_on_curve(x, y):
        raise InvalidPublicKeyError("Cannot encode point that is not on Curve25519.")
    raw = bytes([UNCOMPRESSED_POINT_PREFIX]) + x.to_bytes(COORD_LEN, "big") + y.to_bytes(COORD_LEN, "big")
    return base64.b64encode(raw).decode("ascii")


def _read_der_length(buf: bytes, offset: int) -> tuple[int, int]:
    if offset >= len(buf):
        raise InvalidPublicKeyError("Truncated DER length.")
    first = buf[offset]
    offset += 1
    if first < 0x80:
        return first, offset
    if first == 0x80:
        raise InvalidPublicKeyError("Indefinite DER length is not allowed.")
    num_octets = first & 0x7F
    if num_octets > 4 or offset + num_octets > len(buf):
        raise InvalidPublicKeyError("Invalid or truncated DER multi-byte length.")
    if buf[offset] == 0x00:
        raise InvalidPublicKeyError("Non-minimal DER length encoding (leading zero octet).")
    length = int.from_bytes(buf[offset : offset + num_octets], byteorder="big")
    offset += num_octets
    if length < 0x80:
        raise InvalidPublicKeyError("Non-minimal DER length encoding.")
    if offset + length > len(buf):
        raise InvalidPublicKeyError("DER element length exceeds buffer.")
    return length, offset


def _extract_point_from_spki_der(der_bytes: bytes) -> bytes:
    """Strictly parse X.509 SubjectPublicKeyInfo DER and return inner BIT STRING payload."""
    if len(der_bytes) > MAX_DER_INPUT_LEN:
        raise InvalidPublicKeyError("DER input exceeds maximum allowed length.")
    if len(der_bytes) < 2 or der_bytes[0] != 0x30:
        raise InvalidPublicKeyError("SubjectPublicKeyInfo must start with DER SEQUENCE (0x30).")

    seq_len, pos = _read_der_length(der_bytes, 1)
    if pos + seq_len != len(der_bytes):
        raise InvalidPublicKeyError("Trailing or truncated bytes outside DER SEQUENCE.")

    seq_end = pos + seq_len

    # 1. AlgorithmIdentifier SEQUENCE (0x30) containing a valid EC/X25519 OID
    if pos >= seq_end or der_bytes[pos] != 0x30:
        raise InvalidPublicKeyError("Missing AlgorithmIdentifier SEQUENCE in SPKI.")
    alg_len, alg_start = _read_der_length(der_bytes, pos + 1)
    alg_end = alg_start + alg_len
    if alg_end > seq_end or alg_len < 2 or der_bytes[alg_start] != 0x06:
        raise InvalidPublicKeyError("Invalid or empty AlgorithmIdentifier in SPKI.")
    oid_len, oid_start = _read_der_length(der_bytes, alg_start + 1)
    oid_end = oid_start + oid_len
    if oid_end > alg_end or oid_len == 0:
        raise InvalidPublicKeyError("Truncated AlgorithmIdentifier OID in SPKI.")
    oid_bytes = der_bytes[oid_start:oid_end]
    # Accept id-ecPublicKey (1.2.840.10045.2.1) and id-X25519 (1.3.101.110)
    if oid_bytes not in {b"\x2a\x86\x48\xce\x3d\x02\x01", b"\x2b\x65\x6e"}:
        raise InvalidPublicKeyError("Unsupported SPKI AlgorithmIdentifier OID for Curve25519.")
    pos = alg_end

    # 2. subjectPublicKey BIT STRING (0x03)
    if pos >= seq_end or der_bytes[pos] != 0x03:
        raise InvalidPublicKeyError("Missing subjectPublicKey BIT STRING in SPKI.")
    bs_len, pos = _read_der_length(der_bytes, pos + 1)
    bs_end = pos + bs_len
    if bs_end != seq_end:
        raise InvalidPublicKeyError("Unexpected trailing bytes inside SPKI SEQUENCE.")
    if bs_len < 2:
        raise InvalidPublicKeyError("BIT STRING too short to contain unused-bits octet and point.")

    unused_bits = der_bytes[pos]
    if unused_bits != 0x00:
        raise InvalidPublicKeyError("BIT STRING unused bits count must be 0.")

    return der_bytes[pos + 1 : bs_end]


def validate_public_point(x: int, y: int) -> AffinePoint:
    """Validate that (x, y) is a non-infinity point on the curve in the prime subgroup."""
    if not is_on_curve(x, y):
        raise InvalidPublicKeyError("Public key point is not on Curve25519.")
    # Reject prime-order subgroup check: cofactor * N * P == O, and N * P == O for prime-order points.
    # For a point P in the prime-order subgroup (order N), N * P must equal infinity.
    order_check = _scalar_mul_jacobian(N, (x, y))
    if not _is_jacobian_infinity(order_check):
        raise InvalidPublicKeyError("Public key point is not in the prime-order subgroup.")
    return (x, y)


def parse_public_key(b64: str) -> AffinePoint:
    """Parse a base64 public key (raw 65-byte uncompressed or X.509 SPKI DER) and validate it."""
    raw = _decode_strict_base64(b64, InvalidPublicKeyError, "Public key")
    if len(raw) == UNCOMPRESSED_POINT_LEN:
        point_bytes = raw
    elif len(raw) > UNCOMPRESSED_POINT_LEN and len(raw) <= MAX_DER_INPUT_LEN and raw[0] == 0x30:
        point_bytes = _extract_point_from_spki_der(raw)
    else:
        raise InvalidPublicKeyError(
            "Public key must be a 65-byte uncompressed point or valid X.509 SubjectPublicKeyInfo DER."
        )

    if len(point_bytes) != UNCOMPRESSED_POINT_LEN:
        raise InvalidPublicKeyError(
            f"Uncompressed public key must be {UNCOMPRESSED_POINT_LEN} bytes, got {len(point_bytes)}."
        )
    if point_bytes[0] != UNCOMPRESSED_POINT_PREFIX:
        raise InvalidPublicKeyError(
            f"Public key must use uncompressed prefix 0x04, got 0x{point_bytes[0]:02x}."
        )

    x = int.from_bytes(point_bytes[1 : 1 + COORD_LEN], byteorder="big")
    y = int.from_bytes(point_bytes[1 + COORD_LEN : 1 + 2 * COORD_LEN], byteorder="big")
    return validate_public_point(x, y)


def parse_nonce(b64: str) -> bytes:
    """Parse a base64-encoded nonce and require exactly 32 bytes."""
    raw = _decode_strict_base64(b64, InvalidNonceError, "Nonce")
    if len(raw) != NONCE_LEN:
        raise InvalidNonceError(f"Nonce must be exactly {NONCE_LEN} bytes, got {len(raw)}.")
    return raw


def _is_jacobian_infinity(pt: JacobianPoint) -> bool:
    return pt[2] % P == 0


def _jacobian_double(pt: JacobianPoint) -> JacobianPoint:
    x, y, z = pt
    if z == 0 or y == 0:
        return JACOBIAN_INFINITY
    y_sq = (y * y) % P
    s = (4 * x * y_sq) % P
    x_sq = (x * x) % P
    z_sq = (z * z) % P
    z_fourth = (z_sq * z_sq) % P
    m = (3 * x_sq + A * z_fourth) % P
    x3 = (m * m - 2 * s) % P
    y3 = (m * (s - x3) - 8 * y_sq * y_sq) % P
    z3 = (2 * y * z) % P
    return (x3, y3, z3)


def _jacobian_add(p1: JacobianPoint, p2: JacobianPoint) -> JacobianPoint:
    x1, y1, z1 = p1
    x2, y2, z2 = p2
    if z1 == 0:
        return p2
    if z2 == 0:
        return p1

    z1_sq = (z1 * z1) % P
    z2_sq = (z2 * z2) % P
    u1 = (x1 * z2_sq) % P
    u2 = (x2 * z1_sq) % P
    s1 = (y1 * z2_sq * z2) % P
    s2 = (y2 * z1_sq * z1) % P

    if u1 == u2:
        if s1 == s2:
            return _jacobian_double(p1)
        return JACOBIAN_INFINITY

    h = (u2 - u1) % P
    r = (s2 - s1) % P
    h_sq = (h * h) % P
    h_cu = (h_sq * h) % P
    u1_h_sq = (u1 * h_sq) % P

    x3 = (r * r - h_cu - 2 * u1_h_sq) % P
    y3 = (r * (u1_h_sq - x3) - s1 * h_cu) % P
    z3 = (h * z1 * z2) % P
    return (x3, y3, z3)


def _jacobian_to_affine(pt: JacobianPoint) -> AffinePoint | None:
    x, y, z = pt
    if z == 0:
        return None
    z_inv = pow(z, P - 2, P)
    z_inv_sq = (z_inv * z_inv) % P
    z_inv_cu = (z_inv_sq * z_inv) % P
    return ((x * z_inv_sq) % P, (y * z_inv_cu) % P)


def _scalar_mul_jacobian(scalar: int, point: AffinePoint) -> JacobianPoint:
    """Fixed-256-iteration Montgomery-ladder style scalar multiplication in Jacobian coords.

    Note: Pure Python integer and modular arithmetic is not guaranteed constant-time
    due to interpreter scheduling, branch execution, and variable-time big-int ops.
    """
    r0: JacobianPoint = JACOBIAN_INFINITY
    r1: JacobianPoint = (point[0] % P, point[1] % P, 1)
    for bit_idx in range(255, -1, -1):
        bit = (scalar >> bit_idx) & 1
        if bit == 0:
            r1 = _jacobian_add(r0, r1)
            r0 = _jacobian_double(r0)
        else:
            r0 = _jacobian_add(r0, r1)
            r1 = _jacobian_double(r1)
    return r0


def scalar_multiply(scalar: int, point: AffinePoint) -> AffinePoint | None:
    """Multiply an affine point by scalar and return affine coordinates or None for infinity."""
    if isinstance(scalar, bool) or not isinstance(scalar, int):
        raise InvalidPrivateKeyError("Scalar must be an integer.")
    if scalar < 0 or scalar >= (1 << 256):
        raise InvalidPrivateKeyError("Scalar must be in range [0, 2^256 - 1].")
    jac = _scalar_mul_jacobian(scalar, point)
    return _jacobian_to_affine(jac)


def public_key_from_private(private_key_b64: str) -> str:
    """Derive base64 65-byte uncompressed public key from a base64 private key."""
    d = parse_private_key(private_key_b64)
    shared = scalar_multiply(d, (GX, GY))
    if shared is None:
        raise InvalidPrivateKeyError("Private key scalar produced point at infinity.")
    return encode_public_key(shared[0], shared[1])


def generate_key_material() -> FideliusKeyMaterial:
    """Generate fresh ephemeral Curve25519 key material and a 32-byte nonce."""
    d = secrets.randbelow(N - 1) + 1
    priv_b64 = encode_private_key(d)
    pub_b64 = public_key_from_private(priv_b64)
    nonce_b64 = base64.b64encode(secrets.token_bytes(NONCE_LEN)).decode("ascii")
    return FideliusKeyMaterial(
        private_key_b64=priv_b64,
        public_key_b64=pub_b64,
        nonce_b64=nonce_b64,
    )


def derive_shared_secret(private_key_b64: str, peer_public_key_b64: str) -> bytes:
    """Derive the 32-byte big-endian X coordinate of ECDH(private_key, peer_public_key).

    Raises SharedSecretError if the resulting point is at infinity.
    """
    d = parse_private_key(private_key_b64)
    peer_point = parse_public_key(peer_public_key_b64)
    product = scalar_multiply(d, peer_point)
    if product is None:
        raise SharedSecretError("ECDH scalar multiplication resulted in the point at infinity.")
    x_shared, _ = product
    return x_shared.to_bytes(COORD_LEN, byteorder="big")
