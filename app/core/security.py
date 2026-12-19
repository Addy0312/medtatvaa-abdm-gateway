"""Inbound security helpers: ABDM Webhook JWT, Consent RSA signature, SSRF guard & Internal API key auth."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import socket
import time
from functools import lru_cache
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import Header

from app.core.config import settings
from app.core.exceptions import AbdmAuthFailedException, CallbackValidationFailedException

logger = logging.getLogger(__name__)


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def _reject_json_constant(constant: str) -> Any:
    raise ValueError(f"Non-standard JSON constant not allowed: {constant}")


@lru_cache(maxsize=32)
def _load_rsa_public_key(pem_text: str) -> rsa.RSAPublicKey:
    pub_key = serialization.load_pem_public_key(pem_text.encode("utf-8"))
    if not isinstance(pub_key, rsa.RSAPublicKey):
        raise CallbackValidationFailedException("Configured public key is not an RSA key.")
    return pub_key


def _jwk_to_rsa_public_key(jwk: dict[str, Any]) -> rsa.RSAPublicKey:
    if jwk.get("kty") != "RSA" or not jwk.get("n") or not jwk.get("e"):
        raise CallbackValidationFailedException("Unsupported JWK format; RSA key with n/e required.")
    n_int = int.from_bytes(_b64url_decode(str(jwk["n"])), "big")
    e_int = int.from_bytes(_b64url_decode(str(jwk["e"])), "big")
    return rsa.RSAPublicNumbers(e_int, n_int).public_key()


class JwksKeyCache:
    """Async TTL-cached JWKS resolver for ABDM RS256 key rotation."""

    def __init__(self) -> None:
        self._keys_by_kid: dict[str, rsa.RSAPublicKey] = {}
        self._all_keys: list[rsa.RSAPublicKey] = []
        self._fetched_at: float = 0.0
        self._last_refresh_attempt: float = 0.0
        self._lock = asyncio.Lock()

    def clear(self) -> None:
        self._keys_by_kid.clear()
        self._all_keys.clear()
        self._fetched_at = 0.0
        self._last_refresh_attempt = 0.0

    async def get_key(self, jwks_url: str, kid: Optional[str], ttl_seconds: int = 300) -> Optional[rsa.RSAPublicKey]:
        now = time.monotonic()
        stale = (now - self._fetched_at) >= max(1, ttl_seconds)
        if not stale:
            if kid and kid in self._keys_by_kid:
                return self._keys_by_kid[kid]
            if not kid and len(self._all_keys) == 1:
                return self._all_keys[0]

        # Rate-limit forced refreshes on unknown kid to avoid JWKS DoS
        if not stale and (now - self._last_refresh_attempt) < 10.0:
            return None

        async with self._lock:
            now = time.monotonic()
            stale = (now - self._fetched_at) >= max(1, ttl_seconds)
            if not stale and kid and kid in self._keys_by_kid:
                return self._keys_by_kid[kid]
            if not stale and (now - self._last_refresh_attempt) < 10.0:
                return self._keys_by_kid.get(kid) if kid else (self._all_keys[0] if len(self._all_keys) == 1 else None)

            self._last_refresh_attempt = now
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.get(jwks_url)
                    resp.raise_for_status()
                    data = resp.json()
            except Exception as exc:
                logger.warning("Failed to fetch ABDM JWKS from %s: %s", jwks_url, type(exc).__name__)
                return self._keys_by_kid.get(kid) if kid else (self._all_keys[0] if len(self._all_keys) == 1 else None)

            keys_list = data.get("keys") if isinstance(data, dict) else None
            if not isinstance(keys_list, list):
                return None

            parsed_by_kid: dict[str, rsa.RSAPublicKey] = {}
            parsed_all: list[rsa.RSAPublicKey] = []
            for jwk in keys_list:
                if not isinstance(jwk, dict) or jwk.get("kty") != "RSA":
                    continue
                try:
                    pub = _jwk_to_rsa_public_key(jwk)
                except Exception:
                    continue
                parsed_all.append(pub)
                jwk_kid = jwk.get("kid")
                if isinstance(jwk_kid, str) and jwk_kid:
                    parsed_by_kid[jwk_kid] = pub

            self._keys_by_kid = parsed_by_kid
            self._all_keys = parsed_all
            self._fetched_at = time.monotonic()

            if kid:
                return self._keys_by_kid.get(kid)
            return self._all_keys[0] if len(self._all_keys) == 1 else None


jwks_cache = JwksKeyCache()


def _parse_numeric_claim(value: Any, claim_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CallbackValidationFailedException(f"Invalid JWT '{claim_name}' claim.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise CallbackValidationFailedException(f"Invalid JWT '{claim_name}' claim.")
    return numeric


def _resolve_allowed_algorithms(
    allowed_algorithms: Optional[set[str]],
    has_rsa_key: bool,
    has_hs256_secret: bool,
) -> set[str]:
    if allowed_algorithms is not None:
        return {a.strip().upper() for a in allowed_algorithms if a.strip()}
    # Prevent algorithm confusion: when an RSA key is configured, never implicitly allow HS256.
    if has_hs256_secret and not has_rsa_key and settings.is_local_or_test():
        return {"HS256"}
    if settings.ABDM_JWT_ALLOWED_ALGORITHMS:
        return {a.strip().upper() for a in settings.ABDM_JWT_ALLOWED_ALGORITHMS.split(",") if a.strip()}
    if has_rsa_key:
        return {"RS256", "RS512"}
    if has_hs256_secret:
        return {"HS256"}
    return {"RS256", "RS512"}


def verify_jwt_token(
    token: str,
    *,
    public_key_pem: Optional[str] = None,
    rsa_public_key: Optional[rsa.RSAPublicKey] = None,
    hs256_secret: Optional[str] = None,
    allowed_algorithms: Optional[set[str]] = None,
    expected_issuer: Optional[str] = None,
    expected_audience: Optional[str] = None,
    leeway_seconds: int = 30,
) -> dict[str, Any]:
    """
    Verifies a compact JWS JWT (RS256, RS512, or HS256) and returns its decoded claims.
    Raises CallbackValidationFailedException on any validation failure.
    """
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise CallbackValidationFailedException("Malformed Bearer JWT format.")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"), parse_constant=_reject_json_constant)
        claims = json.loads(_b64url_decode(payload_b64).decode("utf-8"), parse_constant=_reject_json_constant)
        signature = _b64url_decode(sig_b64)
    except Exception as exc:
        raise CallbackValidationFailedException("Unable to decode JWT header/payload/signature.") from exc

    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise CallbackValidationFailedException("JWT header and claims must be JSON objects.")

    alg = str(header.get("alg") or "").upper()
    has_rsa = bool(rsa_public_key or public_key_pem)
    has_hs = bool(hs256_secret)
    allowed = _resolve_allowed_algorithms(allowed_algorithms, has_rsa_key=has_rsa, has_hs256_secret=has_hs)
    if alg not in allowed:
        raise CallbackValidationFailedException(f"Unsupported or disallowed JWT algorithm: {alg or 'none'}.")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")

    if alg in {"RS256", "RS512"}:
        if rsa_public_key is None and not public_key_pem:
            raise CallbackValidationFailedException(f"{alg} JWT received but ABDM_JWT_PUBLIC_KEY_PEM is not configured.")
        hash_alg = hashes.SHA256() if alg == "RS256" else hashes.SHA512()
        try:
            pub_key = rsa_public_key or _load_rsa_public_key(public_key_pem or "")
            pub_key.verify(signature, signing_input, padding.PKCS1v15(), hash_alg)
        except CallbackValidationFailedException:
            raise
        except (InvalidSignature, ValueError, TypeError) as exc:
            raise CallbackValidationFailedException(f"JWT {alg} signature verification failed.") from exc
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
    if exp is None:
        raise CallbackValidationFailedException("JWT missing required 'exp' claim.")
    exp_val = _parse_numeric_claim(exp, "exp")
    if exp_val + leeway_seconds < now:
        raise CallbackValidationFailedException("JWT token has expired.")

    nbf = claims.get("nbf")
    if nbf is not None:
        nbf_val = _parse_numeric_claim(nbf, "nbf")
        if nbf_val - leeway_seconds > now:
            raise CallbackValidationFailedException("JWT token is not yet valid (nbf).")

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
        pub_key = _load_rsa_public_key(public_key_pem)
        pub_key.verify(raw_sig, consent_detail_json.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
        return True
    except CallbackValidationFailedException:
        raise
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise CallbackValidationFailedException("Consent artefact signature verification failed.") from exc


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_outbound_push_url(url: str) -> str:
    """
    Validates an HIU dataPushUrl or outbound DLQ URL against SSRF.
    Requires HTTPS outside local/test (unless ABDM_ALLOW_INSECURE_PUSH_URL=True),
    enforces optional host allowlist, and blocks private/loopback/link-local/metadata IPs.
    """
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError("Outbound URL must be a valid http(s) URL with a hostname.")

    allow_insecure = settings.is_local_or_test() or settings.ABDM_ALLOW_INSECURE_PUSH_URL
    if scheme != "https" and not allow_insecure:
        raise ValueError("Outbound dataPushUrl must use https:// in non-local environments.")

    hostname = parsed.hostname.lower().rstrip(".")
    allowed_hosts = {
        h.strip().lower().rstrip(".")
        for h in settings.ABDM_ALLOWED_PUSH_HOSTS.split(",")
        if h.strip()
    }
    if allowed_hosts and hostname not in allowed_hosts:
        raise ValueError(f"Outbound host '{hostname}' is not in ABDM_ALLOWED_PUSH_HOSTS.")

    # In local/test with explicitly mocked/local endpoints, skip private-IP rejection
    # only if the host is not a cloud metadata IP.
    if hostname in {"169.254.169.254", "metadata.google.internal"}:
        raise ValueError("Cloud metadata endpoints are forbidden as outbound push targets.")

    if settings.is_local_or_test() and not allowed_hosts:
        # Still block literal link-local/metadata IPs even in test mode
        try:
            literal_ip = ipaddress.ip_address(hostname)
            if literal_ip.is_link_local or literal_ip.is_unspecified or literal_ip.is_multicast:
                raise ValueError("Link-local/multicast IP addresses are forbidden as outbound push targets.")
        except ValueError as exc:
            if "forbidden" in str(exc):
                raise
        return cleaned

    # Check literal IP first
    try:
        ip_obj = ipaddress.ip_address(hostname)
        if _is_forbidden_ip(ip_obj):
            raise ValueError(f"Outbound IP '{ip_obj}' is in a forbidden private/internal range.")
        return cleaned
    except ValueError as exc:
        if "forbidden" in str(exc):
            raise

    # Resolve DNS and ensure no resolved address is internal/private/loopback/link-local
    try:
        addr_infos = socket.getaddrinfo(hostname, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Unable to resolve outbound host '{hostname}'.") from exc

    for _family, _socktype, _proto, _canonname, sockaddr in addr_infos:
        resolved_ip = ipaddress.ip_address(sockaddr[0])
        if _is_forbidden_ip(resolved_ip):
            raise ValueError(f"Outbound host '{hostname}' resolves to forbidden IP '{resolved_ip}'.")

    return cleaned


async def verify_abdm_webhook_auth(
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> Optional[dict[str, Any]]:
    """FastAPI dependency enforcing ABDM Bearer JWT verification when ABDM_VERIFY_WEBHOOK_JWT=True."""
    if not settings.ABDM_VERIFY_WEBHOOK_JWT:
        if not settings.is_local_or_test():
            raise AbdmAuthFailedException("ABDM webhook JWT verification must be enabled outside local/test.")
        return None
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AbdmAuthFailedException("Missing Authorization Bearer JWT on ABDM callback.")
    token = authorization[7:].strip()
    if not token:
        raise AbdmAuthFailedException("Empty Authorization Bearer JWT on ABDM callback.")

    rsa_key: Optional[rsa.RSAPublicKey] = None
    if settings.ABDM_JWT_JWKS_URL:
        try:
            header_b64 = token.split(".")[0]
            header = json.loads(_b64url_decode(header_b64).decode("utf-8"), parse_constant=_reject_json_constant)
            kid = header.get("kid") if isinstance(header, dict) else None
            rsa_key = await jwks_cache.get_key(
                settings.ABDM_JWT_JWKS_URL,
                kid=kid if isinstance(kid, str) else None,
                ttl_seconds=settings.ABDM_JWT_JWKS_TTL_SECONDS,
            )
        except Exception:
            rsa_key = None

    try:
        return verify_jwt_token(
            token,
            public_key_pem=settings.ABDM_JWT_PUBLIC_KEY_PEM,
            rsa_public_key=rsa_key,
            hs256_secret=settings.ABDM_JWT_SECRET,
            expected_issuer=settings.ABDM_JWT_ISSUER,
            expected_audience=settings.ABDM_JWT_AUDIENCE,
        )
    except CallbackValidationFailedException as exc:
        raise AbdmAuthFailedException(exc.message) from exc


async def verify_internal_api_key(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
) -> None:
    """FastAPI dependency enforcing X-API-Key on /api/v1 routes (fails closed outside local/test)."""
    expected = (settings.INTERNAL_API_KEY or "").strip()
    if not expected:
        if not settings.is_local_or_test():
            raise AbdmAuthFailedException("INTERNAL_API_KEY is not configured for non-local environment.")
        return
    if not x_api_key or not hmac.compare_digest(x_api_key.encode("utf-8"), expected.encode("utf-8")):
        raise AbdmAuthFailedException("Invalid or missing X-API-Key for internal gateway API.")
