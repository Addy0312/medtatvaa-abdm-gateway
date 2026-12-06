"""ABHA M1 v3 client scaffolding with RSA-OAEP encryption helper (Day 31).

Kept feature-flagged (ABHA_USE_LIVE_SANDBOX=False by default) until Medtatvaa
confirms the exact M1 enrollment/verification flows for certification.
"""

from __future__ import annotations

import base64
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.abdm.session import AbdmSessionManager, session_manager
from app.core.config import settings
from app.core.exceptions import AbdmAuthFailedException, AbdmUnavailableException


def _utc_timestamp_ms() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S") + f".{now.microsecond // 1000:03d}Z"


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
        self.base_url = settings.ABHA_BASE_URL.rstrip("/")
        self._cached_pub_key_pem: Optional[str] = None

    async def _headers(self, request_id: Optional[str] = None) -> dict[str, str]:
        token = await self.session_manager.get_valid_token()
        return {
            "Authorization": f"Bearer {token}",
            "REQUEST-ID": request_id or str(uuid.uuid4()),
            "TIMESTAMP": _utc_timestamp_ms(),
            "Content-Type": "application/json",
        }

    async def fetch_public_certificate(self) -> str:
        """Fetch ABHA v3 RSA public key PEM from /abha/api/v3/profile/public/certificate."""
        if self._cached_pub_key_pem:
            return self._cached_pub_key_pem
        headers = await self._headers()
        url = f"{self.base_url}/abha/api/v3/profile/public/certificate"
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers=headers)
            if resp.status_code != 200:
                raise AbdmUnavailableException(f"ABHA v3 certificate fetch failed (HTTP {resp.status_code}).")
            data = resp.json()
            pub_key = data.get("publicKey") if isinstance(data, dict) else None
            if not pub_key or not isinstance(pub_key, str):
                raise AbdmAuthFailedException("ABHA v3 certificate response missing publicKey.")
            pem = pub_key if "BEGIN PUBLIC KEY" in pub_key else f"-----BEGIN PUBLIC KEY-----\n{pub_key}\n-----END PUBLIC KEY-----"
            self._cached_pub_key_pem = pem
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
        headers = await self._headers()
        payload = {
            "scope": scope or ["abha-address-login", "mobile-verify"],
            "loginHint": login_hint,
            "loginId": encrypted_id,
            "otpSystem": otp_system,
        }
        url = f"{self.base_url}/abha/api/v3/phr/app/login/request/otp"
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
        return {"status_code": resp.status_code, "body": resp.json() if resp.content else {}}

    async def verify_login_otp(
        self,
        txn_id: str,
        otp: str,
        *,
        scope: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """POST /abha/api/v3/phr/app/login/verify with RSA-OAEP encrypted OTP."""
        pub_pem = await self.fetch_public_certificate()
        encrypted_otp = encrypt_abha_v3_field(otp, pub_pem)
        headers = await self._headers()
        payload = {
            "scope": scope or ["abha-address-login", "mobile-verify"],
            "authData": {
                "authMethods": ["otp"],
                "otp": {"txnId": txn_id, "otpValue": encrypted_otp},
            },
        }
        url = f"{self.base_url}/abha/api/v3/phr/app/login/verify"
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
        return {"status_code": resp.status_code, "body": resp.json() if resp.content else {}}


abha_v3_client = AbhaV3Client()
