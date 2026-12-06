"""Inbound ABDM webhook JWT & consent signature verification, plus internal /api/v1 API-key auth (Day 25)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import Header

from app.core.config import settings
from app.core.exceptions import AbdmAuthFailedException, CallbackValidationFailedException


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def verify_jwt_token(
    token: str,
    *,
    public_key_pem: Optional[str] = None,
    hs256_secret: Optional[str] = None,
    expected_issuer: Optional[str] = None,
    expected_audience: Optional[str] = None,
    leeway_seconds: int = 30,
) -> dict[str, Any]:
    """
    Strictly verifies a JWS compact JWT (RS256 or HS256) using cryptography/hmac.
    Rejects alg=none, invalid signatures, expired tokens, and issuer/audience mismatches.
    """
    parts = token.strip().split(".")
    if len(parts) != 3 or not all(parts):
        raise CallbackValidationFailedException("Malformed Bearer JWT format.")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        claims = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        signature = _b64url_decode(sig_b64)
    except Exception as exc:
        raise CallbackValidationFailedException("Unable to decode JWT header/payload/signature.") from exc

    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise CallbackValidationFailedException("JWT header and claims must be JSON objects.")

    alg = str(header.get("alg") or "").upper()
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")

    if alg == "RS256":
        if not public_key_pem:
            raise CallbackValidationFailedException("RS256 JWT received but ABDM_JWT_PUBLIC_KEY_PEM is not configured.")
        try:
            pub_key = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
            if not isinstance(pub_key, rsa.RSAPublicKey):
                raise CallbackValidationFailedException("Configured JWT public key is not an RSA key.")
            pub_key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
        except CallbackValidationFailedException:
            raise
        except (InvalidSignature, ValueError, TypeError) as exc:
            raise CallbackValidationFailedException("JWT RS256 signature verification failed.") from exc
    elif alg == "HS256":
        if not hs256_secret:
            raise CallbackValidationFailedException("HS256 JWT received but ABDM_JWT_SECRET is not configured.")
        expected_sig = hmac.new(hs256_secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected_sig):
            raise CallbackValidationFailedException("JWT HS256 signature verification failed.")
    else:
        raise CallbackValidationFailedException(f"Unsupported or disallowed JWT algorithm: {alg or 'none'}.")

    now = time.time()
    exp = claims.get("exp")
    if exp is not None:
        try:
            if float(exp) + leeway_seconds < now:
                raise CallbackValidationFailedException("JWT token has expired.")
        except (TypeError, ValueError) as exc:
            raise CallbackValidationFailedException("Invalid JWT 'exp' claim.") from exc

    nbf = claims.get("nbf")
    if nbf is not None:
        try:
            if float(nbf) - leeway_seconds > now:
                raise CallbackValidationFailedException("JWT token is not yet valid (nbf).")
        except (TypeError, ValueError) as exc:
            raise CallbackValidationFailedException("Invalid JWT 'nbf' claim.") from exc

    if expected_issuer and claims.get("iss") != expected_issuer:
        raise CallbackValidationFailedException("JWT issuer mismatch.")

    if expected_audience:
        aud = claims.get("aud")
        aud_list = aud if isinstance(aud, list) else [aud]
        if expected_audience not in aud_list:
            raise CallbackValidationFailedException("JWT audience mismatch.")

    return claims


def verify_consent_artefact_signature(
    consent_detail_json: str,
    signature_b64: Optional[str],
    public_key_pem: Optional[str] = None,
) -> bool:
    """
    Verifies an RSA-SHA256 signature over the canonical consentDetail JSON.
    Returns True if valid; raises CallbackValidationFailedException if invalid.
    """
    if not signature_b64 or not signature_b64.strip():
        raise CallbackValidationFailedException("Missing consent artefact signature.")
    if not public_key_pem:
        raise CallbackValidationFailedException("ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM is not configured.")
    try:
        raw_sig = base64.b64decode(signature_b64.strip(), validate=True)
        pub_key = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
        if not isinstance(pub_key, rsa.RSAPublicKey):
            raise CallbackValidationFailedException("Consent signing public key must be an RSA key.")
        pub_key.verify(raw_sig, consent_detail_json.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
        return True
    except CallbackValidationFailedException:
        raise
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise CallbackValidationFailedException("Consent artefact signature verification failed.") from exc


async def verify_abdm_webhook_auth(
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> Optional[dict[str, Any]]:
    """FastAPI dependency enforcing ABDM Bearer JWT verification when ABDM_VERIFY_WEBHOOK_JWT=True."""
    if not settings.ABDM_VERIFY_WEBHOOK_JWT:
        return None
    if not authorization or not authorization.lower().startswith("bearer "):
        raise CallbackValidationFailedException("Missing Authorization Bearer JWT on ABDM callback.")
    token = authorization[7:].strip()
    if not token:
        raise CallbackValidationFailedException("Empty Authorization Bearer JWT on ABDM callback.")
    return verify_jwt_token(
        token,
        public_key_pem=settings.ABDM_JWT_PUBLIC_KEY_PEM,
        hs256_secret=settings.ABDM_JWT_SECRET,
        expected_issuer=settings.ABDM_JWT_ISSUER,
        expected_audience=settings.ABDM_JWT_AUDIENCE,
    )


async def verify_internal_api_key(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
) -> None:
    """FastAPI dependency enforcing X-API-Key on /api/v1 routes when INTERNAL_API_KEY is configured."""
    expected = settings.INTERNAL_API_KEY
    if not expected:
        return
    if not x_api_key or not hmac.compare_digest(x_api_key.encode("utf-8"), expected.encode("utf-8")):
        raise AbdmAuthFailedException("Invalid or missing X-API-Key for internal gateway API.")
