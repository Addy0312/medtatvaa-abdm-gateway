"""Tests for Phase 6 Days 25-28: Webhook JWT/Signature Auth, Retry/DLQ, Idempotency & PHI Log Masking."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.exceptions import CallbackValidationFailedException
from app.core.logging_config import PhiSecretRedactionFilter, redact_phi_and_secrets
from app.core.security import verify_consent_artefact_signature, verify_jwt_token
from app.main import app
from app.schemas.abdm.consent import ConsentHipNotifyRequest
from app.services.consent_service import ConsentService
from app.services.retry_service import DeadLetterService, execute_with_retry


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _make_hs256_jwt(claims: dict, secret: str) -> str:
    h = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    p = _b64url(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()
    return f"{h}.{p}.{_b64url(sig)}"


def _make_rsa_pair():
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("utf-8")
    return priv, pub_pem


def _make_rs256_jwt(claims: dict, priv) -> str:
    h = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    p = _b64url(json.dumps(claims, separators=(",", ":")).encode())
    sig = priv.sign(f"{h}.{p}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{h}.{p}.{_b64url(sig)}"


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def client(db_session: AsyncSession):
    async def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac
    app.dependency_overrides.pop(get_db, None)


def test_jwt_verification_rs256_hs256_and_rejections():
    priv, pub_pem = _make_rsa_pair()
    now = int(time.time())
    tok_rs = _make_rs256_jwt({"sub": "abdm", "iss": "abdm-sbx", "aud": "hip-1", "exp": now + 300}, priv)
    claims = verify_jwt_token(tok_rs, public_key_pem=pub_pem, expected_issuer="abdm-sbx", expected_audience="hip-1")
    assert claims["sub"] == "abdm"

    tok_hs = _make_hs256_jwt({"sub": "abdm", "exp": now + 300}, "my-secret")
    assert verify_jwt_token(tok_hs, hs256_secret="my-secret")["sub"] == "abdm"

    # Expired
    tok_exp = _make_hs256_jwt({"sub": "abdm", "exp": now - 120}, "my-secret")
    with pytest.raises(CallbackValidationFailedException):
        verify_jwt_token(tok_exp, hs256_secret="my-secret")

    # alg=none rejected
    h_none = _b64url(json.dumps({"alg": "none"}).encode())
    p_none = _b64url(json.dumps({"sub": "attacker"}).encode())
    with pytest.raises(CallbackValidationFailedException):
        verify_jwt_token(f"{h_none}.{p_none}.sig", hs256_secret="my-secret")

    # Wrong signature
    with pytest.raises(CallbackValidationFailedException):
        verify_jwt_token(tok_hs, hs256_secret="wrong-secret")

    # Wrong issuer / audience
    with pytest.raises(CallbackValidationFailedException):
        verify_jwt_token(tok_rs, public_key_pem=pub_pem, expected_issuer="wrong-iss")
    with pytest.raises(CallbackValidationFailedException):
        verify_jwt_token(tok_rs, public_key_pem=pub_pem, expected_audience="wrong-aud")


@pytest.mark.asyncio
async def test_webhook_jwt_and_internal_api_key_enforcement(client: AsyncClient):
    secret = "test-webhook-secret"
    valid_jwt = _make_hs256_jwt({"sub": "abdm", "exp": int(time.time()) + 300}, secret)

    with (
        patch.object(settings, "ABDM_VERIFY_WEBHOOK_JWT", True),
        patch.object(settings, "ABDM_JWT_SECRET", secret),
    ):
        # Missing Bearer -> 400 CALLBACK_VALIDATION_FAILED
        r_no_auth = await client.post(
            "/api/v3/consent/request/hip/notify",
            json={"notification": {"status": "REQUESTED", "consentId": "c-jwt-1"}},
            headers={"REQUEST-ID": str(uuid.uuid4())},
        )
        assert r_no_auth.status_code == 400
        assert r_no_auth.json()["error_code"] == "CALLBACK_VALIDATION_FAILED"

        # Valid Bearer -> 202
        with patch("app.api.v3.consent._handle_consent_notify_background", new_callable=AsyncMock):
            r_ok = await client.post(
                "/api/v3/consent/request/hip/notify",
                json={"notification": {"status": "REQUESTED", "consentId": "c-jwt-1"}},
                headers={"REQUEST-ID": str(uuid.uuid4()), "Authorization": f"Bearer {valid_jwt}"},
            )
        assert r_ok.status_code == 202

    with patch.object(settings, "INTERNAL_API_KEY", "super-internal-key"):
        # Health stays accessible without API key
        assert (await client.get("/api/v1/health")).status_code == 200
        # Mutating internal route without key -> 401
        r_unauth = await client.get("/api/v1/dlq")
        assert r_unauth.status_code == 401
        # With valid key -> 200
        r_auth = await client.get("/api/v1/dlq", headers={"X-API-Key": "super-internal-key"})
        assert r_auth.status_code == 200


@pytest.mark.asyncio
async def test_consent_artefact_signature_verification(db_session: AsyncSession):
    priv, pub_pem = _make_rsa_pair()
    now = datetime.now(timezone.utc)
    cid = f"c-sig-{uuid.uuid4().hex[:6]}"
    req = ConsentHipNotifyRequest.model_validate(
        {
            "notification": {
                "status": "GRANTED",
                "consentId": cid,
                "consentDetail": {
                    "consentId": cid,
                    "createdAt": now.isoformat(),
                    "patient": {"id": "sig@sbx"},
                    "careContexts": [{"patientReference": "P1", "careContextReference": "CC1"}],
                    "hiTypes": ["DiagnosticReport"],
                    "permission": {
                        "dateRange": {"from": (now - timedelta(days=1)).isoformat(), "to": now.isoformat()},
                        "dataEraseAt": (now + timedelta(days=10)).isoformat(),
                    },
                },
            }
        }
    )
    canonical = json.dumps(
        req.notification.consentDetail.model_dump(mode="json", by_alias=True),
        sort_keys=True,
        separators=(",", ":"),
    )
    sig_b64 = base64.b64encode(
        priv.sign(canonical.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    ).decode("ascii")

    assert verify_consent_artefact_signature(canonical, sig_b64, public_key_pem=pub_pem) is True

    with (
        patch.object(settings, "ABDM_VERIFY_CONSENT_SIGNATURE", True),
        patch.object(settings, "ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM", pub_pem),
    ):
        # Missing signature -> rejected
        res_bad = await ConsentService.process_consent_notify(db_session, uuid.uuid4(), req)
        assert res_bad.error is not None

        # Valid signature -> accepted
        req.notification.signature = sig_b64
        res_ok = await ConsentService.process_consent_notify(db_session, uuid.uuid4(), req)
        assert res_ok.error is None


@pytest.mark.asyncio
async def test_retry_backoff_and_dlq_endpoints(client: AsyncClient, db_session: AsyncSession):
    calls = 0

    async def _flaky():
        nonlocal calls
        calls += 1
        if calls < 3:
            return {"status_code": 503, "error": "temporary"}
        return {"status_code": 202, "body": {}}

    res, attempts = await execute_with_retry(_flaky, max_attempts=3, base_delay_seconds=0.0)
    assert res["status_code"] == 202
    assert attempts == 3

    # Non-retryable 400 stops on attempt 1
    non_retry_calls = 0

    async def _bad_req():
        nonlocal non_retry_calls
        non_retry_calls += 1
        return {"status_code": 400, "body": {"error": "bad"}}

    res400, att400 = await execute_with_retry(_bad_req, max_attempts=3, base_delay_seconds=0.0)
    assert res400["status_code"] == 400
    assert att400 == 1

    # DLQ persistence + API list / replay / discard
    ev = await DeadLetterService.record_dead_letter(
        db_session,
        request_id=str(uuid.uuid4()),
        method="POST",
        endpoint="/api/hiecm/consent/v3/request/hip/on-notify",
        payload={"test": True},
        attempts=3,
        last_status_code=503,
        last_error="Gateway timeout",
    )
    r_list = await client.get("/api/v1/dlq?status=PENDING_RETRY")
    assert r_list.status_code == 200
    assert r_list.json()["count"] == 1

    with patch("app.api.v1.dlq.abdm_client.request_json", new_callable=AsyncMock, return_value={"status_code": 202, "body": {}}):
        r_replay = await client.post(f"/api/v1/dlq/{ev.id}/replay")
    assert r_replay.status_code == 200
    assert r_replay.json()["status"] == "REPLAYED"

    r_discard = await client.post(f"/api/v1/dlq/{ev.id}/discard")
    assert r_discard.status_code == 200
    assert r_discard.json()["status"] == "DISCARDED"


def test_phi_and_secret_log_redaction():
    raw = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc.xyz "
        "clientId=SBX_001234 clientSecret=supersecret123 "
        "abha=ramesh.kumar@sbx abha_no=91-1234-5678-9012 "
        "mobile=+91-9876543210 otp=654321"
    )
    masked = redact_phi_and_secrets(raw)
    assert "eyJhbGciOiJIUzI1NiJ9" not in masked
    assert "SBX_001234" not in masked
    assert "supersecret123" not in masked
    assert "ramesh.kumar@sbx" not in masked
    assert "91-1234-5678-9012" not in masked
    assert "9876543210" not in masked
    assert "654321" not in masked
    assert "ra***@sbx" in masked
    assert "+91-******3210" in masked

    flt = PhiSecretRedactionFilter()
    rec = logging.LogRecord("test", logging.INFO, "f.py", 1, "User %s otp=%s", ("aditya@sbx", "123456"), None)
    assert flt.filter(rec) is True
    assert "aditya@sbx" not in rec.getMessage()
    assert "123456" not in rec.getMessage()
