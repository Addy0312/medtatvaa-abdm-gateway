import asyncio
from datetime import datetime, timezone
import re
import time
from typing import Any, Optional
import uuid
import httpx

from app.core.config import settings
from app.core.exceptions import AbdmAuthFailedException, AbdmUnavailableException


def _utc_timestamp_ms() -> str:
    now = datetime.now(timezone.utc)
    ms = now.microsecond // 1000
    return now.strftime("%Y-%m-%dT%H:%M:%S") + f".{ms:03d}Z"


def _build_session_url(base_url: str, session_path: str) -> str:
    cleaned_base = base_url.strip().rstrip("/")
    if cleaned_base.endswith("/gateway"):
        cleaned_base = cleaned_base[: -len("/gateway")].rstrip("/")
    cleaned_path = session_path.strip().rstrip("/")
    if not cleaned_path.startswith("/"):
        cleaned_path = f"/{cleaned_path}"
    return f"{cleaned_base}{cleaned_path}"


def _normalise_error_code(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if text.endswith(":"):
        text = text[:-1].strip()
    match = re.match(r"^([A-Za-z0-9_-]+)(?::\s*.*)?$", text)
    if match:
        return match.group(1).strip()
    return text


def _extract_error_codes(data: Any) -> set[str]:
    codes: set[str] = set()
    if not isinstance(data, dict):
        return codes

    for key in ("code", "errorCode", "error_code"):
        val = data.get(key)
        norm = _normalise_error_code(val)
        if norm:
            codes.add(norm)

    err_obj = data.get("error")
    if isinstance(err_obj, dict):
        for key in ("code", "errorCode", "error_code", "type"):
            val = err_obj.get(key)
            norm = _normalise_error_code(val)
            if norm:
                codes.add(norm)
    elif isinstance(err_obj, str):
        norm = _normalise_error_code(err_obj)
        if norm:
            codes.add(norm)

    fault_obj = data.get("fault")
    if isinstance(fault_obj, dict):
        for key in ("code", "faultcode", "errorCode"):
            val = fault_obj.get(key)
            norm = _normalise_error_code(val)
            if norm:
                codes.add(norm)

    return codes


def _safe_parse_json(response: httpx.Response) -> Optional[dict[str, Any]]:
    try:
        parsed = response.json()
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _is_edge_block_html(response: httpx.Response) -> bool:
    if response.status_code != 403:
        return False
    content_type = (response.headers.get("content-type") or "").lower()
    body_lower = (response.text or "").lower()
    return "text/html" in content_type or "<html" in body_lower or "request blocked" in body_lower


class AbdmSessionManager:
    """
    Manages ABDM Gateway session tokens with in-memory caching,
    expiration buffers, and race-condition locking.
    """

    def __init__(self) -> None:
        self._access_token: Optional[str] = None
        self._expires_at: float = 0.0
        self._last_expires_in: int = 1200
        self._lock = asyncio.Lock()
        self._http_client: Optional[httpx.AsyncClient] = None

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or getattr(self._http_client, "is_closed", False):
            self._http_client = httpx.AsyncClient(timeout=10.0)
        return self._http_client

    async def aclose(self) -> None:
        if self._http_client is not None and not getattr(self._http_client, "is_closed", False):
            await self._http_client.aclose()
        self._http_client = None

    async def get_valid_token(self) -> str:
        """
        Returns a valid cached token, or fetches a fresh token if expired.
        """
        now = time.monotonic()
        if self._access_token and (self._expires_at - now > 60):
            return self._access_token

        async with self._lock:
            now = time.monotonic()
            if self._access_token and (self._expires_at - now > 60):
                return self._access_token

            token, expires_in = await self._fetch_new_token()
            self._access_token = token
            self._last_expires_in = expires_in
            self._expires_at = time.monotonic() + expires_in
            return self._access_token

    async def _fetch_new_token(self) -> tuple[str, int]:
        """
        Calls ABDM v3 session endpoint once to exchange client credentials for a token.
        """
        if not settings.ABDM_CLIENT_ID or not settings.ABDM_CLIENT_SECRET:
            raise AbdmAuthFailedException(
                "ABDM_CLIENT_ID or ABDM_CLIENT_SECRET is missing in configuration."
            )

        url = _build_session_url(settings.ABDM_BASE_URL, settings.ABDM_SESSION_PATH)
        headers = {
            "REQUEST-ID": str(uuid.uuid4()),
            "TIMESTAMP": _utc_timestamp_ms(),
            "X-CM-ID": settings.ABDM_CM_ID,
            "Content-Type": "application/json",
        }
        payload = {
            "clientId": settings.ABDM_CLIENT_ID,
            "clientSecret": settings.ABDM_CLIENT_SECRET,
            "grantType": "client_credentials",
        }

        try:
            client = self._get_http_client()
            response = await client.post(url, headers=headers, json=payload)

            status = response.status_code

            if status in (200, 202):
                data = _safe_parse_json(response)
                if not data:
                    raise AbdmAuthFailedException(
                        "ABDM session response did not contain a valid JSON object."
                    )
                access_token = data.get("accessToken")
                if not access_token or not isinstance(access_token, str):
                    raise AbdmAuthFailedException(
                        "ABDM session response did not contain an accessToken."
                    )
                raw_expires_in = data.get("expiresIn", 1200)
                try:
                    expires_in = int(raw_expires_in)
                    if expires_in <= 0:
                        expires_in = 1200
                except (TypeError, ValueError):
                    expires_in = 1200
                return access_token, expires_in

            if _is_edge_block_html(response):
                raise AbdmUnavailableException(
                    "ABDM edge/WAF returned HTTP 403 ('Request blocked') HTML page; "
                    "this is a network or IP block, not a credentials verdict."
                )

            payload_json = _safe_parse_json(response)
            codes = _extract_error_codes(payload_json)

            if "ABDM-1027" in codes:
                raise AbdmUnavailableException(
                    "ABDM gateway rejected request with code ABDM-1027 (24-hour rate block); do not retry."
                )
            if "ABDM-1022" in codes or status == 429:
                raise AbdmUnavailableException(
                    "ABDM gateway rate limit exceeded (ABDM-1022 or HTTP 429); try again later."
                )
            if "ABDM-1015" in codes:
                raise AbdmAuthFailedException(
                    "ABDM gateway refused request body (ABDM-1015); verify grantType is 'client_credentials'."
                )
            if status == 401 or "900901" in codes:
                raise AbdmAuthFailedException(
                    "ABDM authentication failed (401 / code 900901); check clientId and clientSecret for this environment."
                )
            if status == 400:
                raise AbdmAuthFailedException(
                    f"ABDM session request rejected with HTTP 400 (code(s): {', '.join(sorted(codes)) or 'unknown'})."
                )
            if status == 403:
                raise AbdmUnavailableException(
                    "ABDM gateway returned HTTP 403; verify IP allowlisting or network access (not a credentials verdict)."
                )
            if status >= 500 or "ABDM-9999" in codes or "ABDM-1024" in codes:
                raise AbdmUnavailableException(
                    f"ABDM gateway service error (HTTP {status}, code(s): {', '.join(sorted(codes)) or 'none'})."
                )

            raise AbdmUnavailableException(
                f"ABDM gateway returned unexpected HTTP status {status}."
            )

        except (AbdmAuthFailedException, AbdmUnavailableException):
            raise
        except httpx.RequestError as exc:
            raise AbdmUnavailableException(
                f"Network error connecting to ABDM Gateway ({type(exc).__name__})."
            )

    async def invalidate_token(self, failed_token: Optional[str] = None) -> None:
        """
        Thread/coroutine-safe token invalidation under lock.
        When failed_token is provided, only invalidates if the cached token still matches it,
        preventing concurrent 401 retries from wiping a freshly fetched token.
        """
        async with self._lock:
            if failed_token is None or self._access_token == failed_token:
                self.clear_cache()

    def clear_cache(self):
        """Forces next request to refresh the token."""
        self._access_token = None
        self._expires_at = 0.0


session_manager = AbdmSessionManager()
