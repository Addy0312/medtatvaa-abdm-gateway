# tests/unit/test_abdm_client_v3.py
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import httpx
import pytest

from app.abdm.client import AbdmClient


def _is_valid_uuid(val: str | None) -> bool:
    if not val:
        return False
    try:
        UUID(val)
        return True
    except ValueError:
        return False


def _assert_base_v3_headers(headers: httpx.Headers, expect_hip_id: bool, expect_link_token: str | None = None) -> None:
    assert headers["Authorization"].startswith("Bearer ")
    assert _is_valid_uuid(headers.get("REQUEST-ID"))
    assert headers.get("TIMESTAMP", "").endswith("Z")
    assert "." in headers.get("TIMESTAMP", "")
    assert headers.get("X-CM-ID")
    if expect_hip_id:
        assert headers.get("X-HIP-ID")
    else:
        assert "X-HIP-ID" not in headers
    if expect_link_token is not None:
        assert headers.get("X-LINK-TOKEN") == expect_link_token


@pytest.mark.asyncio
async def test_all_seven_v3_client_methods_paths_methods_headers_and_payload_cleaning(monkeypatch):
    recorded: list[tuple[str, str, dict[str, str], dict[str, Any]]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body_json = json.loads(request.content.decode("utf-8")) if request.content else {}
        recorded.append((request.method, request.url.path, request.headers, body_json))
        status = 202 if request.method == "PATCH" else 200
        return httpx.Response(status_code=status, json={"ok": True})

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def _client_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _client_factory)

    mock_session = MagicMock()
    mock_session.get_valid_token = AsyncMock(return_value="tok-123")
    mock_session.clear_cache = MagicMock()

    client = AbdmClient(session_mgr=mock_session)

    dirty_payload = {
        "requestId": "11111111-1111-1111-1111-111111111111",
        "timestamp": "2020-01-01T00:00:00.000Z",
        "transactionId": "22222222-2222-2222-2222-222222222222",
        "response": {"requestId": "33333333-3333-3333-3333-333333333333"},
    }

    r1 = await client.post_on_discover(dict(dirty_payload))
    assert r1["status_code"] == 200 and _is_valid_uuid(r1["request_id"])

    r2 = await client.post_on_link_init(dict(dirty_payload))
    assert r2["status_code"] == 200 and _is_valid_uuid(r2["request_id"])

    r3 = await client.post_on_link_confirm(dict(dirty_payload))
    assert r3["status_code"] == 200 and _is_valid_uuid(r3["request_id"])

    r4 = await client.generate_link_token({"abhaAddress": "u@sbx", "requestId": "drop-me", "timestamp": "drop-me"})
    assert r4["status_code"] == 200 and _is_valid_uuid(r4["request_id"])

    r5 = await client.link_care_contexts(
        {"abhaAddress": "u@sbx", "requestId": "drop-me", "timestamp": "drop-me"},
        link_token="jwt-link-token",
    )
    assert r5["status_code"] == 200 and _is_valid_uuid(r5["request_id"])

    r6 = await client.post_consent_on_notify({"acknowledgement": {"status": "OK"}, "timestamp": "drop-me"})
    assert r6["status_code"] == 200 and _is_valid_uuid(r6["request_id"])

    r7 = await client.update_bridge_url("https://bridge.example.com")
    assert r7["status_code"] == 202 and _is_valid_uuid(r7["request_id"])

    assert len(recorded) == 7

    expectations = [
        ("POST", "/api/hiecm/user-initiated-linking/v3/patient/care-context/on-discover", False, None),
        ("POST", "/api/hiecm/user-initiated-linking/v3/link/care-context/on-init", False, None),
        ("POST", "/api/hiecm/user-initiated-linking/v3/link/care-context/on-confirm", False, None),
        ("POST", "/api/hiecm/v3/token/generate-token", True, None),
        ("POST", "/api/hiecm/hip/v3/link/carecontext", True, "jwt-link-token"),
        ("POST", "/api/hiecm/consent/v3/request/hip/on-notify", False, None),
        ("PATCH", "/api/hiecm/gateway/v3/bridge/url", False, None),
    ]

    for idx, (exp_method, exp_path, exp_hip, exp_link_tok) in enumerate(expectations):
        method, path, headers, body = recorded[idx]
        assert method == exp_method
        assert path == exp_path
        _assert_base_v3_headers(headers, expect_hip_id=exp_hip, expect_link_token=exp_link_tok)
        assert "requestId" not in body
        assert "timestamp" not in body

    assert recorded[0][3]["response"]["requestId"] == "33333333-3333-3333-3333-333333333333"
    assert recorded[6][3] == {"url": "https://bridge.example.com"}


@pytest.mark.asyncio
async def test_client_retries_once_on_401_and_handles_network_errors(monkeypatch):
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(status_code=401, json={"error": "expired"})
        return httpx.Response(status_code=200, json={"status": "ok"})

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def _client_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _client_factory)

    mock_session = MagicMock()
    mock_session.get_valid_token = AsyncMock(side_effect=["stale-token", "fresh-token"])
    mock_session.clear_cache = MagicMock()

    client = AbdmClient(session_mgr=mock_session)
    res = await client.post_on_discover({"transactionId": "33333333-3333-3333-3333-333333333333"})
    assert res["status_code"] == 200
    assert calls == 2
    mock_session.clear_cache.assert_called_once()

    async def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    fail_transport = httpx.MockTransport(failing_handler)

    def _fail_client_factory(*args, **kwargs):
        kwargs["transport"] = fail_transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _fail_client_factory)
    err_res = await client.post_on_discover({"transactionId": "33333333-3333-3333-3333-333333333333"})
    assert err_res["status_code"] == 503
    assert "error" in err_res
    assert _is_valid_uuid(err_res["request_id"])


def test_strip_top_level_meta_drops_requestid_timestamp_and_none_values():
    from app.abdm.client import _strip_top_level_meta

    cleaned = _strip_top_level_meta(
        {"requestId": "r", "timestamp": "t", "patient": None, "error": None, "response": {"requestId": "x"}, "keep": 0}
    )
    assert cleaned == {"response": {"requestId": "x"}, "keep": 0}
