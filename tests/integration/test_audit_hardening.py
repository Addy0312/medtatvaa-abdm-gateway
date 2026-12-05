"""Regression tests for all bugs fixed during the pre-Day-20 production hardening audit."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.abdm.client import AbdmClient
from app.abdm.session import AbdmSessionManager
from app.core.database import Base, get_db
from app.core.exceptions import AbdmAuthFailedException
from app.main import app
from app.models.entities import CareContextRecord, ConsentArtefactRecord, GatewayTransaction, LinkSession, TransactionStatus
from app.schemas.abdm.consent import ConsentHipNotifyRequest
from app.schemas.abdm.hip_linking import CallbackResponseRef, OnCareContextCallback, OnGenerateTokenCallback
from app.schemas.abdm.linking import CareContextRef, LinkInitRequest, PatientLinkInitQuery
from app.services.consent_service import ConsentService
from app.services.fhir_validator import _is_valid_instant, _is_valid_uri, validate_document_bundle
from app.services.fidelius_curve import (
    GX,
    GY,
    InvalidPrivateKeyError,
    InvalidPublicKeyError,
    is_on_curve,
    parse_public_key,
    scalar_multiply,
)
from app.services.linking_service import LinkingService
from scripts.register_bridge_url import validate_bridge_url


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


@pytest.mark.asyncio
async def test_validation_handler_serializes_value_errors_as_422(client: AsyncClient):
    res = await client.post(
        "/api/v1/care-contexts/hip-link",
        json={
            "local_patient_id": "P1",
            "abha_address": "user@sbx",
            "patient_name": "Test",
            "gender": "M",
            "year_of_birth": 2099,
            "care_context_references": ["REF-1"],
        },
    )
    assert res.status_code == 422
    body = res.json()
    assert body["error_code"] == "VALIDATION_FAILED"
    assert isinstance(body["details"], list)


@pytest.mark.asyncio
async def test_patient_idempotency_conflict_and_cross_operation_409(client: AsyncClient):
    idem = f"pat-idem-{uuid.uuid4().hex[:8]}"
    payload1 = {
        "local_patient_id": "P-100",
        "abha_address": "pat100@sbx",
        "name": "Patient One",
        "gender": "F",
        "year_of_birth": 1990,
    }
    r1 = await client.post("/api/v1/patients", json=payload1, headers={"x-idempotency-key": idem})
    assert r1.status_code == 201

    # Identical replay succeeds
    r2 = await client.post("/api/v1/patients", json=payload1, headers={"x-idempotency-key": idem})
    assert r2.status_code == 201

    # Changed body under same key returns 409
    payload2 = dict(payload1, name="Different Name")
    r3 = await client.post("/api/v1/patients", json=payload2, headers={"x-idempotency-key": idem})
    assert r3.status_code == 409
    assert r3.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_CONFLICT"

    # Cross-operation reuse returns 409 (not 500)
    r4 = await client.post(
        "/api/v1/abha/verify-or-link",
        json={"abha_address": "pat100@sbx", "auth_mode": "MOBILE_OTP"},
        headers={"x-idempotency-key": idem},
    )
    assert r4.status_code == 409
    assert r4.json()["error_code"] == "IDEMPOTENCY_OPERATION_CONFLICT"


@pytest.mark.asyncio
async def test_care_context_normalizes_abha_and_rejects_conflict(client: AsyncClient):
    idem1 = f"cc-idem-{uuid.uuid4().hex[:8]}"
    idem2 = f"cc-idem-{uuid.uuid4().hex[:8]}"
    ref = f"US-{uuid.uuid4().hex[:6]}"
    r1 = await client.post(
        "/api/v1/care-contexts",
        json={
            "local_patient_id": "P-200",
            "abha_address": "  MixedCase@SBX ",
            "care_context_reference": ref,
            "display_name": "Ultrasound Abdomen",
        },
        headers={"x-idempotency-key": idem1},
    )
    assert r1.status_code == 201
    assert r1.json()["abha_address"] == "mixedcase@sbx"

    # Conflicting local_patient_id for same (abha_address, care_context_reference) returns 409
    r2 = await client.post(
        "/api/v1/care-contexts",
        json={
            "local_patient_id": "P-OTHER",
            "abha_address": "mixedcase@sbx",
            "care_context_reference": ref,
            "display_name": "Ultrasound Abdomen",
        },
        headers={"x-idempotency-key": idem2},
    )
    assert r2.status_code == 409
    assert r2.json()["error_code"] == "CARE_CONTEXT_CONFLICT"


@pytest.mark.asyncio
async def test_abha_confirm_otp_rejects_non_abha_tx_and_consistent_replay(
    client: AsyncClient, db_session: AsyncSession
):
    other_tx = GatewayTransaction(
        gateway_transaction_id=f"gw_{uuid.uuid4().hex[:16]}",
        idempotency_key=f"other-{uuid.uuid4().hex[:8]}",
        operation_type="REPORT_SHARE",
        status=TransactionStatus.PENDING,
    )
    db_session.add(other_tx)
    await db_session.commit()

    r_bad = await client.post(
        "/api/v1/abha/confirm-otp",
        json={"transaction_id": other_tx.gateway_transaction_id, "otp": "123456"},
    )
    assert r_bad.status_code == 404

    idem = f"abha-{uuid.uuid4().hex[:8]}"
    r_init = await client.post(
        "/api/v1/abha/verify-or-link",
        json={"abha_address": "user@sbx", "auth_mode": "MOBILE_OTP"},
        headers={"x-idempotency-key": idem},
    )
    assert r_init.status_code == 200
    tx_id = r_init.json()["transaction_id"]

    r_conf1 = await client.post("/api/v1/abha/confirm-otp", json={"transaction_id": tx_id, "otp": "123456"})
    r_conf2 = await client.post("/api/v1/abha/confirm-otp", json={"transaction_id": tx_id, "otp": "123456"})
    assert r_conf1.status_code == 200
    assert r_conf2.status_code == 200
    assert r_conf1.json()["profile"] == r_conf2.json()["profile"]

    r_replay = await client.post(
        "/api/v1/abha/verify-or-link",
        json={"abha_address": "user@sbx", "auth_mode": "MOBILE_OTP"},
        headers={"x-idempotency-key": idem},
    )
    assert r_replay.status_code == 200
    assert r_replay.json()["status"] == "COMPLETED"
    assert r_replay.json()["action_required"] is None


@pytest.mark.asyncio
async def test_health_503_does_not_leak_exception_details():
    class _BrokenSession:
        async def execute(self, *_args, **_kwargs):
            raise RuntimeError("secret-db-password-leak@db.internal:5432")

    async def _broken_db():
        yield _BrokenSession()

    app.dependency_overrides[get_db] = _broken_db
    try:
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            res = await ac.get("/api/v1/health")
        assert res.status_code == 503
        assert "secret-db-password-leak" not in res.text
        assert res.json()["detail"] == {"status": "unhealthy", "database": "unreachable"}
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_consent_state_machine_prevents_resurrection_and_normalizes_tz(db_session: AsyncSession):
    consent_id = f"consent-{uuid.uuid4().hex[:8]}"
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    req_grant = ConsentHipNotifyRequest.model_validate(
        {
            "notification": {
                "status": "GRANTED",
                "consentId": consent_id,
                "consentDetail": {
                    "consentId": consent_id,
                    "createdAt": now_naive.isoformat(),
                    "patient": {"id": "patient@sbx"},
                    "careContexts": [{"patientReference": "P1", "careContextReference": "CC1"}],
                    "hiTypes": ["DiagnosticReport"],
                    "permission": {
                        "accessMode": "VIEW",
                        "dateRange": {
                            "from": (now_naive - timedelta(days=1)).isoformat(),
                            "to": now_naive.isoformat(),
                        },
                        "dataEraseAt": (now_naive + timedelta(days=30)).isoformat(),
                    },
                },
            }
        }
    )
    assert req_grant.notification.consentDetail.permission.dataEraseAt.tzinfo is not None

    out1 = await ConsentService.process_consent_notify(db_session, uuid.uuid4(), req_grant)
    assert out1.error is None

    req_revoke = ConsentHipNotifyRequest.model_validate(
        {"notification": {"status": "REVOKED", "consentId": consent_id}}
    )
    out2 = await ConsentService.process_consent_notify(db_session, uuid.uuid4(), req_revoke)
    assert out2.error is None

    # Replayed GRANTED must NOT resurrect REVOKED consent
    out3 = await ConsentService.process_consent_notify(db_session, uuid.uuid4(), req_grant)
    assert out3.error is not None
    assert out3.acknowledgement is None
    assert await ConsentService.get_valid_consent(db_session, consent_id) is None


def test_consent_schema_rejects_inverted_date_range_and_blank_id():
    now = datetime.now(timezone.utc)
    with pytest.raises(ValidationError):
        ConsentHipNotifyRequest.model_validate(
            {
                "notification": {
                    "status": "GRANTED",
                    "consentId": "   ",
                }
            }
        )
    with pytest.raises(ValidationError):
        ConsentHipNotifyRequest.model_validate(
            {
                "notification": {
                    "status": "GRANTED",
                    "consentId": "c-1",
                    "consentDetail": {
                        "consentId": "c-1",
                        "createdAt": now.isoformat(),
                        "patient": {"id": "p@sbx"},
                        "permission": {
                            "dateRange": {
                                "from": (now + timedelta(days=2)).isoformat(),
                                "to": now.isoformat(),
                            },
                            "dataEraseAt": (now + timedelta(days=10)).isoformat(),
                        },
                    },
                }
            }
        )


def test_hip_callback_correlation_prefers_response_request_id():
    cb1 = OnGenerateTokenCallback(
        requestId="inbound-id",
        response=CallbackResponseRef(requestId="outbound-corr-id"),
    )
    assert cb1.correlation_request_id() == "outbound-corr-id"

    cb2 = OnCareContextCallback(
        requestId="inbound-id",
        response=CallbackResponseRef(requestId="outbound-corr-id-2"),
    )
    assert cb2.correlation_request_id() == "outbound-corr-id-2"


@pytest.mark.asyncio
async def test_session_invalidate_token_does_not_wipe_fresh_token():
    mgr = AbdmSessionManager()
    mgr._access_token = "fresh-token-2"
    mgr._expires_at = 9999999999.0

    await mgr.invalidate_token("stale-token-1")
    assert mgr._access_token == "fresh-token-2"

    await mgr.invalidate_token("fresh-token-2")
    assert mgr._access_token is None


@pytest.mark.asyncio
async def test_abdm_client_returns_401_on_auth_failed():
    mock_mgr = AbdmSessionManager()
    with patch.object(mock_mgr, "get_valid_token", side_effect=AbdmAuthFailedException("Bad creds")):
        client = AbdmClient(session_mgr=mock_mgr)
        res = await client.request_json("POST", "/test", {})
    assert res["status_code"] == 401
    assert res["error_code"] == "ABDM_AUTH_FAILED"


@pytest.mark.asyncio
async def test_link_init_rejects_mismatched_patient_ref_and_otp_failure(db_session: AsyncSession):
    cc = CareContextRecord(
        id=str(uuid.uuid4()),
        local_patient_id="P-REAL",
        abha_address="linkuser@sbx",
        care_context_reference="CC-1",
        display_name="Study 1",
        is_linked=0,
    )
    db_session.add(cc)
    await db_session.commit()

    bad_patient_req = LinkInitRequest(
        transactionId=uuid.uuid4(),
        abhaAddress="linkuser@sbx",
        patient=PatientLinkInitQuery(
            referenceNumber="P-WRONG",
            careContexts=[CareContextRef(referenceNumber="CC-1")],
        ),
    )
    res1 = await LinkingService.process_link_init(db_session, uuid.uuid4(), bad_patient_req)
    assert res1.error is not None
    assert res1.link is None

    good_req = LinkInitRequest(
        transactionId=uuid.uuid4(),
        abhaAddress="linkuser@sbx",
        patient=PatientLinkInitQuery(
            referenceNumber="P-REAL",
            careContexts=[CareContextRef(referenceNumber="CC-1")],
        ),
    )
    with patch("app.services.linking_service.send_link_otp", side_effect=RuntimeError("SMS down")):
        res2 = await LinkingService.process_link_init(db_session, uuid.uuid4(), good_req)
    assert res2.error is not None
    assert res2.error.code == "ABDM-9999"
    assert res2.link is None
    sessions = (await db_session.execute(select(LinkSession).where(LinkSession.abha_address == "linkuser@sbx"))).scalars().all()
    assert len(sessions) == 0


def test_fidelius_curve_hardened_edges():
    assert is_on_curve(True, False) is False
    with pytest.raises(InvalidPrivateKeyError):
        scalar_multiply(-1, (GX, GY))
    with pytest.raises(InvalidPrivateKeyError):
        scalar_multiply(1 << 256, (GX, GY))
    with pytest.raises(InvalidPrivateKeyError):
        scalar_multiply(True, (GX, GY))

    # Empty AlgorithmIdentifier SEQUENCE (30 00) must be rejected
    pt = b"\x04" + GX.to_bytes(32, "big") + GY.to_bytes(32, "big")
    bad_spki = b"\x30\x46\x30\x00\x03\x42\x00" + pt
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(base64.b64encode(bad_spki).decode("ascii"))

    # Non-minimal DER multi-byte length (leading 0x00) must be rejected
    non_minimal = b"\x30\x82\x00\x4b\x30\x05\x06\x03\x2b\x65\x6e\x03\x42\x00" + pt
    with pytest.raises(InvalidPublicKeyError):
        parse_public_key(base64.b64encode(non_minimal).decode("ascii"))


def test_fhir_validator_hardened_checks():
    assert _is_valid_uri("http:foo") is False
    assert _is_valid_uri("https:///bar") is False
    assert _is_valid_uri("oid:1.2.3.4") is True
    assert _is_valid_instant("2026-10-31T10:25:00.123456789Z") is True

    rep = validate_document_bundle({"resourceType": "Bundle", "id": "bad id!", "type": "document"})
    assert any(i.code == "BUNDLE_ID_INVALID" for i in rep.issues)


def test_register_bridge_url_rejects_userinfo_and_query():
    with pytest.raises(ValueError):
        validate_bridge_url("https://user:pass@gateway.example.com")
    with pytest.raises(ValueError):
        validate_bridge_url("https://gateway.example.com?foo=bar")
    with pytest.raises(ValueError):
        validate_bridge_url("https://gateway.example.com#frag")
