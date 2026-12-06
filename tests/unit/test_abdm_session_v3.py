import re
from unittest.mock import AsyncMock, patch
import httpx
import pytest

from app.abdm.session import AbdmSessionManager
from app.core.config import settings
from app.core.exceptions import AbdmAuthFailedException, AbdmUnavailableException


def _assert_no_secrets_leaked(message: str, secret: str = "super_secret_value_999", token: str = "tok_secret_abc_123"):
    assert secret not in message
    assert token not in message


@pytest.mark.asyncio
async def test_v3_request_url_headers_body_and_no_auth_header():
    mgr = AbdmSessionManager()
    captured_calls: list[tuple[str, dict[str, str], dict]] = []

    async def fake_post(url, headers=None, json=None, **kwargs):
        captured_calls.append((url, dict(headers or {}), dict(json or {})))
        return httpx.Response(
            status_code=202,
            json={
                "accessToken": "tok_secret_abc_123",
                "expiresIn": 1200,
                "refreshExpiresIn": 3600,
                "refreshToken": "ref_secret_xyz_789",
                "tokenType": "bearer",
            },
            request=httpx.Request("POST", url),
        )

    with (
        patch.object(settings, "ABDM_BASE_URL", "https://dev.abdm.gov.in"),
        patch.object(settings, "ABDM_SESSION_PATH", "/api/hiecm/gateway/v3/sessions"),
        patch.object(settings, "ABDM_CM_ID", "sbx"),
        patch.object(settings, "ABDM_CLIENT_ID", "client_id_123456"),
        patch.object(settings, "ABDM_CLIENT_SECRET", "super_secret_value_999"),
        patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, side_effect=fake_post),
    ):
        token1 = await mgr.get_valid_token()
        assert token1 == "tok_secret_abc_123"
        assert len(captured_calls) == 1

        url1, hdrs1, body1 = captured_calls[0]
        assert url1 == "https://dev.abdm.gov.in/api/hiecm/gateway/v3/sessions"
        assert hdrs1["X-CM-ID"] == "sbx"
        assert hdrs1["Content-Type"] == "application/json"
        assert "REQUEST-ID" in hdrs1
        assert "TIMESTAMP" in hdrs1
        assert all(k.lower() != "authorization" for k in hdrs1)
        assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$", hdrs1["TIMESTAMP"])
        assert body1 == {
            "clientId": "client_id_123456",
            "clientSecret": "super_secret_value_999",
            "grantType": "client_credentials",
        }

        # Force cache refresh and verify a fresh REQUEST-ID is generated per call
        mgr.clear_cache()
        await mgr.get_valid_token()
        assert len(captured_calls) == 2
        url2, hdrs2, _ = captured_calls[1]
        assert url2 == url1
        assert hdrs2["REQUEST-ID"] != hdrs1["REQUEST-ID"]


@pytest.mark.asyncio
async def test_base_url_with_gateway_suffix_normalised():
    mgr = AbdmSessionManager()
    seen_urls: list[str] = []

    async def fake_post(url, headers=None, json=None, **kwargs):
        seen_urls.append(url)
        return httpx.Response(
            status_code=200,
            json={"accessToken": "tok_secret_abc_123", "expiresIn": 900},
            request=httpx.Request("POST", url),
        )

    with (
        patch.object(settings, "ABDM_BASE_URL", "https://dev.abdm.gov.in/gateway/"),
        patch.object(settings, "ABDM_SESSION_PATH", "/api/hiecm/gateway/v3/sessions/"),
        patch.object(settings, "ABDM_CLIENT_ID", "cid_1234"),
        patch.object(settings, "ABDM_CLIENT_SECRET", "super_secret_value_999"),
        patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, side_effect=fake_post),
    ):
        token = await mgr.get_valid_token()
        assert token == "tok_secret_abc_123"
        assert seen_urls == ["https://dev.abdm.gov.in/api/hiecm/gateway/v3/sessions"]


@pytest.mark.asyncio
async def test_expires_in_honoured_by_cache_and_defaults_to_1200():
    mgr = AbdmSessionManager()
    resp = httpx.Response(
        status_code=202,
        json={"accessToken": "tok_secret_abc_123"},
        request=httpx.Request("POST", "https://dev.abdm.gov.in/api/hiecm/gateway/v3/sessions"),
    )
    now = [1000.0]

    with (
        patch.object(settings, "ABDM_CLIENT_ID", "cid_1234"),
        patch.object(settings, "ABDM_CLIENT_SECRET", "super_secret_value_999"),
        patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, return_value=resp) as mock_post,
        patch("app.abdm.session.time.monotonic", side_effect=lambda: now[0]),
    ):
        # Default expiresIn is 1200 -> expires at 2200, valid until 2140 (60s buffer)
        t1 = await mgr.get_valid_token()
        assert t1 == "tok_secret_abc_123"
        assert mgr._last_expires_in == 1200

        # At t=1500, remaining is 700 > 60 -> cached
        now[0] = 1500.0
        t2 = await mgr.get_valid_token()
        assert t2 == "tok_secret_abc_123"
        assert mock_post.call_count == 1

        # At t=2200, expired -> refreshes
        now[0] = 2200.0
        t3 = await mgr.get_valid_token()
        assert t3 == "tok_secret_abc_123"
        assert mock_post.call_count == 2


@pytest.mark.asyncio
async def test_401_900901_auth_failed_and_no_secret_leak():
    mgr = AbdmSessionManager()
    resp = httpx.Response(
        status_code=401,
        json={"code": "900901", "message": "Invalid Credentials for super_secret_value_999"},
        request=httpx.Request("POST", "https://dev.abdm.gov.in/api/hiecm/gateway/v3/sessions"),
    )

    with (
        patch.object(settings, "ABDM_CLIENT_ID", "cid_1234"),
        patch.object(settings, "ABDM_CLIENT_SECRET", "super_secret_value_999"),
        patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, return_value=resp),
    ):
        with pytest.raises(AbdmAuthFailedException) as exc_info:
            await mgr.get_valid_token()
        _assert_no_secrets_leaked(str(exc_info.value))
        _assert_no_secrets_leaked(exc_info.value.message)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_code",
    ["ABDM-1015", "ABDM-1015: Invalid grantType or body"],
)
async def test_400_abdm_1015_bare_and_with_colon_space(raw_code):
    mgr = AbdmSessionManager()
    resp = httpx.Response(
        status_code=400,
        json={"error": {"code": raw_code, "message": "super_secret_value_999"}},
        request=httpx.Request("POST", "https://dev.abdm.gov.in/api/hiecm/gateway/v3/sessions"),
    )

    with (
        patch.object(settings, "ABDM_CLIENT_ID", "cid_1234"),
        patch.object(settings, "ABDM_CLIENT_SECRET", "super_secret_value_999"),
        patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, return_value=resp),
    ):
        with pytest.raises(AbdmAuthFailedException) as exc_info:
            await mgr.get_valid_token()
        _assert_no_secrets_leaked(str(exc_info.value))
        assert "ABDM-1015" in exc_info.value.message


@pytest.mark.asyncio
async def test_html_403_edge_block_is_unavailable_not_credentials():
    mgr = AbdmSessionManager()
    html_body = (
        "<html><body><h1>Request blocked</h1>"
        "<p>token=tok_secret_abc_123 secret=super_secret_value_999</p></body></html>"
    )
    resp = httpx.Response(
        status_code=403,
        headers={"content-type": "text/html; charset=utf-8"},
        text=html_body,
        request=httpx.Request("POST", "https://dev.abdm.gov.in/api/hiecm/gateway/v3/sessions"),
    )

    with (
        patch.object(settings, "ABDM_CLIENT_ID", "cid_1234"),
        patch.object(settings, "ABDM_CLIENT_SECRET", "super_secret_value_999"),
        patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, return_value=resp),
    ):
        with pytest.raises(AbdmUnavailableException) as exc_info:
            await mgr.get_valid_token()
        msg_lower = exc_info.value.message.lower()
        assert "not a credentials" in msg_lower
        _assert_no_secrets_leaked(str(exc_info.value))
        _assert_no_secrets_leaked(exc_info.value.message)


@pytest.mark.asyncio
async def test_5xx_and_network_error_raise_unavailable_without_leaking_secrets():
    mgr = AbdmSessionManager()
    resp_503 = httpx.Response(
        status_code=503,
        text="Service Unavailable super_secret_value_999 tok_secret_abc_123",
        request=httpx.Request("POST", "https://dev.abdm.gov.in/api/hiecm/gateway/v3/sessions"),
    )

    with (
        patch.object(settings, "ABDM_CLIENT_ID", "cid_1234"),
        patch.object(settings, "ABDM_CLIENT_SECRET", "super_secret_value_999"),
        patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, return_value=resp_503),
    ):
        with pytest.raises(AbdmUnavailableException) as exc_503:
            await mgr.get_valid_token()
        _assert_no_secrets_leaked(str(exc_503.value))

    mgr.clear_cache()
    with (
        patch.object(settings, "ABDM_CLIENT_ID", "cid_1234"),
        patch.object(settings, "ABDM_CLIENT_SECRET", "super_secret_value_999"),
        patch.object(
            httpx.AsyncClient,
            "post",
            new_callable=AsyncMock,
            side_effect=httpx.ConnectError("connect failed super_secret_value_999"),
        ),
    ):
        with pytest.raises(AbdmUnavailableException) as exc_net:
            await mgr.get_valid_token()
        _assert_no_secrets_leaked(str(exc_net.value))
