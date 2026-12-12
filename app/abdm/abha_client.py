"""ABHA M1 v3 client with RSA-OAEP encryption, TTL cert caching, pooled HTTP client, and 401 refresh (Day 31)."""

from __future__ import annotations

import asyncio
import base64
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.abdm.session import AbdmSessionManager, session_manager
from app.core.config import settings
from app.core.exceptions import AbdmAuthFailedException, AbdmUnavailableException

logger = logging.getLogger(__name__)


def _utc_timestamp_ms() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S") + f".{now.microsecond // 1000:03d}Z"


def _safe_json(resp: httpx.Response) -> Any:
    if not resp.content:
        return {}
    try:
        return resp.json()
    except Exception:
        return {"raw": (resp.text or "")[:300]}


def encrypt_abha_v3_field(plaintext: str, public_key_pem: str) -> str:
    """Encrypt an ABHA v3 sensitive field (Aadhaar/mobile/OTP) with RSA-OAEP SHA-1."""
    if not plaintext:
        raise ValueError("Plaintext must not be empty.")
    pub_key = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
    if not isinstance(pub_key, rsa.RSAPublicKey):
        raise ValueError("ABHA v3 public certificate must be an RSA public key.")
    ciphertext = pub_key.encrypt(
        plaintext.encode("utf-8"),
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA1()),
            algorithm=hashes.SHA1(),
            label=None,
        ),
    )
    return base64.b64encode(ciphertext).decode("ascii")


class AbhaV3Client:
    """HTTP client for ABDM ABHA M1 v3 endpoints (https://abhasbx.abdm.gov.in)."""

    def __init__(self, session_mgr: Optional[AbdmSessionManager] = None):
        self.session_manager = session_mgr or session_manager
        self._base_url_override: Optional[str] = None
        self._cached_pub_key_pem: Optional[str] = None
        self._cert_fetched_at: float = 0.0
        self._cert_lock = asyncio.Lock()
        self._http_client: Optional[httpx.AsyncClient] = None

    @property
    def base_url(self) -> str:
        return (self._base_url_override or settings.ABHA_BASE_URL).rstrip("/")

    @base_url.setter
    def base_url(self, value: str) -> None:
        self._base_url_override = value.rstrip("/")

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or getattr(self._http_client, "is_closed", False):
            self._http_client = httpx.AsyncClient(timeout=15.0)
        return self._http_client

    async def aclose(self) -> None:
        if self._http_client is not None and not getattr(self._http_client, "is_closed", False):
            await self._http_client.aclose()
        self._http_client = None

    def invalidate_certificate_cache(self) -> None:
        self._cached_pub_key_pem = None
        self._cert_fetched_at = 0.0

    async def _headers(self, request_id: Optional[str] = None, token: Optional[str] = None) -> dict[str, str]:
        bearer = token or await self.session_manager.get_valid_token()
        return {
            "Authorization": f"Bearer {bearer}",
            "REQUEST-ID": request_id or str(uuid.uuid4()),
            "TIMESTAMP": _utc_timestamp_ms(),
            "X-CM-ID": settings.ABDM_CM_ID,
            "Content-Type": "application/json",
        }

    async def _post_with_auth_retry(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        req_id = str(uuid.uuid4())
        try:
            token = await self.session_manager.get_valid_token()
            headers = await self._headers(request_id=req_id, token=token)
            client = self._get_http_client()
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 401:
                if isinstance(self.session_manager, AbdmSessionManager):
                    await self.session_manager.invalidate_token(token)
                else:
                    self.session_manager.clear_cache()
                fresh_token = await self.session_manager.get_valid_token()
                retry_headers = await self._headers(request_id=req_id, token=fresh_token)
                resp = await client.post(url, headers=retry_headers, json=payload)
            return {"status_code": resp.status_code, "body": _safe_json(resp), "request_id": req_id}
        except (AbdmAuthFailedException, AbdmUnavailableException):
            raise
        except Exception as exc:
            logger.warning("ABHA v3 POST %s failed (%s): %s", url, type(exc).__name__, str(exc)[:200])
            raise AbdmUnavailableException(f"ABHA v3 network error: {type(exc).__name__}") from exc

    async def fetch_public_certificate(self, *, force_refresh: bool = False) -> str:
        """Fetch ABHA v3 RSA public key PEM from /abha/api/v3/profile/public/certificate with TTL cache."""
        now = time.monotonic()
        if (
            not force_refresh
            and self._cached_pub_key_pem
            and (now - self._cert_fetched_at) < max(1, settings.ABHA_CERT_CACHE_TTL_SECONDS)
        ):
            return self._cached_pub_key_pem

        async with self._cert_lock:
            now = time.monotonic()
            if (
                not force_refresh
                and self._cached_pub_key_pem
                and (now - self._cert_fetched_at) < max(1, settings.ABHA_CERT_CACHE_TTL_SECONDS)
            ):
                return self._cached_pub_key_pem

            token = await self.session_manager.get_valid_token()
            headers = await self._headers(token=token)
            url = f"{self.base_url}/abha/api/v3/profile/public/certificate"
            try:
                client = self._get_http_client()
                resp = await client.get(url, headers=headers)
                if resp.status_code == 401:
                    if isinstance(self.session_manager, AbdmSessionManager):
                        await self.session_manager.invalidate_token(token)
                    else:
                        self.session_manager.clear_cache()
                    fresh_token = await self.session_manager.get_valid_token()
                    resp = await client.get(url, headers=await self._headers(token=fresh_token))
                if resp.status_code != 200:
                    raise AbdmUnavailableException(f"ABHA v3 certificate fetch failed (HTTP {resp.status_code}).")
                data = _safe_json(resp)
                pub_key = data.get("publicKey") if isinstance(data, dict) else None
                if not pub_key or not isinstance(pub_key, str):
                    raise AbdmAuthFailedException("ABHA v3 certificate response missing publicKey.")
                pem = (
                    pub_key
                    if "BEGIN PUBLIC KEY" in pub_key
                    else f"-----BEGIN PUBLIC KEY-----\n{pub_key}\n-----END PUBLIC KEY-----"
                )
                self._cached_pub_key_pem = pem
                self._cert_fetched_at = time.monotonic()
                return pem
            except (AbdmAuthFailedException, AbdmUnavailableException):
                raise
            except Exception as exc:
                raise AbdmUnavailableException(f"ABHA v3 certificate fetch network error: {type(exc).__name__}") from exc

    async def request_login_otp(
        self,
        login_id: str,
        *,
        scope: Optional[list[str]] = None,
        login_hint: str = "abha-address",
        otp_system: str = "abdm",
    ) -> dict[str, Any]:
        """POST /abha/api/v3/phr/app/login/request/otp with RSA-OAEP encrypted loginId."""
        pub_pem = await self.fetch_public_certificate()
        encrypted_id = encrypt_abha_v3_field(login_id, pub_pem)
        payload = {
            "scope": scope or ["abha-address-login", "mobile-verify"],
            "loginHint": login_hint,
            "loginId": encrypted_id,
            "otpSystem": otp_system,
        }
        url = f"{self.base_url}/abha/api/v3/phr/web/login/abha/request/otp"
        return await self._post_with_auth_retry(url, payload)

    async def verify_login_otp(
        self,
        txn_id: str,
        otp: str,
        *,
        scope: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """POST /abha/api/v3/phr/web/login/abha/verify with RSA-OAEP encrypted OTP."""
        pub_pem = await self.fetch_public_certificate()
        encrypted_otp = encrypt_abha_v3_field(otp, pub_pem)
        payload = {
            "scope": scope or ["abha-address-login", "mobile-verify"],
            "authData": {
                "authMethods": ["otp"],
                "otp": {"txnId": txn_id, "otpValue": encrypted_otp},
            },
        }
        url = f"{self.base_url}/abha/api/v3/phr/web/login/abha/verify"
        return await self._post_with_auth_retry(url, payload)


abha_v3_client = AbhaV3Client()
