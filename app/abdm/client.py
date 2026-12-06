# app/abdm/client.py
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.abdm.circuit_breaker import CircuitBreaker
from app.abdm.session import AbdmSessionManager, session_manager
from app.core.config import settings
from app.core.exceptions import AbdmAuthFailedException
from app.core.security import validate_outbound_push_url

logger = logging.getLogger(__name__)


def _utc_timestamp_ms() -> str:
    now = datetime.now(timezone.utc)
    ms = now.microsecond // 1000
    return now.strftime("%Y-%m-%dT%H:%M:%S") + f".{ms:03d}Z"


def _strip_top_level_meta(payload: dict[str, Any]) -> dict[str, Any]:
    cleaned = dict(payload)
    cleaned.pop("requestId", None)
    cleaned.pop("timestamp", None)
    # ABDM treats absent optional fields differently from explicit nulls: drop top-level None values.
    return {k: v for k, v in cleaned.items() if v is not None}


class AbdmClient:
    """
    HTTP client for all outbound ABDM v3 Gateway communication.
    Automatically handles bearer token injection, standard ABDM v3 headers,
    401 cache-clear retry, and safe error responses.
    """

    def __init__(self, session_mgr: Optional[AbdmSessionManager] = None):
        self.session_manager = session_mgr or session_manager
        self._base_url_override: Optional[str] = None
        self._http_client: Optional[httpx.AsyncClient] = None
        self.circuit_breaker = CircuitBreaker(
            failure_threshold=settings.ABDM_CIRCUIT_BREAKER_FAILURE_THRESHOLD,
            recovery_seconds=settings.ABDM_CIRCUIT_BREAKER_RECOVERY_SECONDS,
        )

    @property
    def base_url(self) -> str:
        return (self._base_url_override or settings.ABDM_BASE_URL).rstrip("/")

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

    def _build_headers(
        self,
        token: str,
        request_id: str,
        include_hip_id: bool = False,
        link_token: Optional[str] = None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "Authorization": f"Bearer {token}",
            "REQUEST-ID": request_id,
            "TIMESTAMP": _utc_timestamp_ms(),
            "X-CM-ID": settings.ABDM_CM_ID,
            "Content-Type": "application/json",
        }
        if include_hip_id:
            headers["X-HIP-ID"] = settings.ABDM_HIP_ID
        if link_token is not None:
            headers["X-LINK-TOKEN"] = link_token
        return headers

    async def request_json(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any],
        include_hip_id: bool = False,
        link_token: Optional[str] = None,
        expected_status: Optional[int] = None,
        request_id: Optional[str] = None,
    ) -> dict[str, Any]:
        req_id = request_id or str(uuid.uuid4())
        sanitized_payload = _strip_top_level_meta(payload)
        path = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        url = f"{self.base_url}{path}"

        if not self.circuit_breaker.allow_request():
            logger.warning("ABDM circuit breaker OPEN; fast-failing %s %s (request_id=%s)", method.upper(), path, req_id)
            return {
                "status_code": 503,
                "error": "ABDM outbound circuit breaker is OPEN",
                "error_code": "CIRCUIT_OPEN",
                "request_id": req_id,
            }

        started_at = time.monotonic()
        try:
            token = await self.session_manager.get_valid_token()
            headers = self._build_headers(
                token=token,
                request_id=req_id,
                include_hip_id=include_hip_id,
                link_token=link_token,
            )

            client = self._get_http_client()
            response = await client.request(
                method=method.upper(),
                url=url,
                json=sanitized_payload,
                headers=headers,
            )

            if response.status_code == 401:
                if isinstance(self.session_manager, AbdmSessionManager):
                    await self.session_manager.invalidate_token(token)
                else:
                    self.session_manager.clear_cache()
                fresh_token = await self.session_manager.get_valid_token()
                retry_headers = self._build_headers(
                    token=fresh_token,
                    request_id=req_id,
                    include_hip_id=include_hip_id,
                    link_token=link_token,
                )
                client = self._get_http_client()
                response = await client.request(
                    method=method.upper(),
                    url=url,
                    json=sanitized_payload,
                    headers=retry_headers,
                )

            status = response.status_code
            if status >= 500 or status == 429:
                self.circuit_breaker.record_failure(started_at=started_at)
            elif 200 <= status < 400:
                self.circuit_breaker.record_success()

            if status == 503:
                snippet = (response.text or "")[:300]
                logger.warning(
                    "ABDM v3 %s %s returned 503 (request_id=%s): %s",
                    method.upper(),
                    path,
                    req_id,
                    snippet,
                )
                return {
                    "status_code": 503,
                    "error": f"ABDM gateway returned HTTP 503: {snippet}",
                    "request_id": req_id,
                }

            is_ok = (status == expected_status) if expected_status is not None else (200 <= status < 300)
            if not is_ok:
                snippet = (response.text or "")[:300]
                logger.warning(
                    "ABDM v3 %s %s unexpected status %s (request_id=%s): %s",
                    method.upper(),
                    path,
                    status,
                    req_id,
                    snippet,
                )

            body: Any = {}
            if response.content:
                try:
                    body = response.json()
                except Exception:
                    body = {"raw": response.text[:300]}

            return {
                "status_code": status,
                "body": body,
                "request_id": req_id,
            }

        except AbdmAuthFailedException as exc:
            logger.warning(
                "ABDM v3 %s %s auth failed (request_id=%s): %s",
                method.upper(),
                path,
                req_id,
                str(exc)[:300],
            )
            return {
                "status_code": 401,
                "error": str(exc),
                "error_code": exc.error_code,
                "request_id": req_id,
            }
        except Exception as exc:
            self.circuit_breaker.record_failure(started_at=started_at)
            logger.warning(
                "ABDM v3 %s %s failed (request_id=%s, err_type=%s): %s",
                method.upper(),
                path,
                req_id,
                type(exc).__name__,
                str(exc)[:300],
            )
            return {
                "status_code": 503,
                "error": str(exc),
                "request_id": req_id,
            }

    async def post_on_discover(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request_json(
            method="POST",
            endpoint="/api/hiecm/user-initiated-linking/v3/patient/care-context/on-discover",
            payload=payload,
            include_hip_id=False,
        )

    async def post_on_link_init(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request_json(
            method="POST",
            endpoint="/api/hiecm/user-initiated-linking/v3/link/care-context/on-init",
            payload=payload,
            include_hip_id=False,
        )

    async def post_on_link_confirm(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request_json(
            method="POST",
            endpoint="/api/hiecm/user-initiated-linking/v3/link/care-context/on-confirm",
            payload=payload,
            include_hip_id=False,
        )

    async def generate_link_token(
        self,
        payload: dict[str, Any],
        request_id: Optional[str] = None,
    ) -> dict[str, Any]:
        return await self.request_json(
            method="POST",
            endpoint="/api/hiecm/v3/token/generate-token",
            payload=payload,
            include_hip_id=True,
            request_id=request_id,
        )

    async def link_care_contexts(
        self,
        payload: dict[str, Any],
        link_token: str,
        request_id: Optional[str] = None,
    ) -> dict[str, Any]:
        return await self.request_json(
            method="POST",
            endpoint="/api/hiecm/hip/v3/link/carecontext",
            payload=payload,
            include_hip_id=True,
            link_token=link_token,
            request_id=request_id,
        )

    async def post_consent_on_notify(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request_json(
            method="POST",
            endpoint="/api/hiecm/consent/v3/request/hip/on-notify",
            payload=payload,
            include_hip_id=False,
        )

    async def post_hi_on_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request_json(
            method="POST",
            endpoint="/api/hiecm/data-flow/v3/health-information/hip/on-request",
            payload=payload,
            include_hip_id=True,
        )

    async def post_hi_notify(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request_json(
            method="POST",
            endpoint="/api/hiecm/data-flow/v3/health-information/notify",
            payload=payload,
            include_hip_id=True,
        )

    async def push_encrypted_health_info(
        self,
        data_push_url: str,
        payload: dict[str, Any],
        request_id: Optional[str] = None,
    ) -> dict[str, Any]:
        req_id = request_id or str(uuid.uuid4())
        try:
            validated_url = validate_outbound_push_url(data_push_url)
        except ValueError as exc:
            logger.warning("Blocked invalid HIU dataPushUrl (request_id=%s): %s", req_id, str(exc))
            return {
                "status_code": 400,
                "error": str(exc),
                "error_code": "INVALID_PUSH_URL",
                "request_id": req_id,
            }

        headers = {
            "Content-Type": "application/json",
            "REQUEST-ID": req_id,
            "TIMESTAMP": _utc_timestamp_ms(),
        }
        try:
            client = self._get_http_client()
            response = await client.post(
                url=validated_url,
                json=payload,
                headers=headers,
                timeout=30.0,
                follow_redirects=False,
            )
            body: Any = {}
            if response.content:
                try:
                    body = response.json()
                except Exception:
                    body = {"raw": response.text[:300]}
            return {
                "status_code": response.status_code,
                "body": body,
                "request_id": req_id,
            }
        except Exception as exc:
            # Do NOT trip the central ABDM Gateway circuit breaker on third-party HIU push failures.
            logger.warning(
                "HIU data push to %s failed (request_id=%s, err_type=%s): %s",
                validated_url,
                req_id,
                type(exc).__name__,
                str(exc)[:300],
            )
            return {
                "status_code": 503,
                "error": str(exc),
                "request_id": req_id,
            }

    async def update_bridge_url(self, url: str) -> dict[str, Any]:
        return await self.request_json(
            method="PATCH",
            endpoint="/api/hiecm/gateway/v3/bridge/url",
            payload={"url": url},
            include_hip_id=False,
            expected_status=202,
        )


# Global client singleton
abdm_client = AbdmClient()
