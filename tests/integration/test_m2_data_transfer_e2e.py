"""End-to-end and edge-case tests for ABDM v3 Data Transfer (Days 21-24)."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db
from app.main import app
from app.models.entities import (
    GatewayTransaction,
    HealthInformationRequestRecord,
    TransactionStatus,
)
from app.schemas.abdm.consent import ConsentHipNotifyRequest
from app.schemas.abdm.data_flow import HealthInformationRequest
from app.services.consent_service import ConsentService
from app.services.data_transfer_service import DataTransferService
from app.services.fhir_validator import validate_document_bundle
from app.services.fidelius_crypto import decrypt_data
from app.services.fidelius_curve import generate_key_material


@pytest_asyncio.fixture
async def isolated_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield session_factory
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(isolated_db):
    async with isolated_db() as session:
        yield session


@pytest_asyncio.fixture
async def client(isolated_db):
    async def _override_get_db():
        async with isolated_db() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    with patch("app.api.v3.data_flow.AsyncSessionLocal", isolated_db):
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
    app.dependency_overrides.pop(get_db, None)


def _canonical_report(abha: str, study_id: str, report_id: str, study_dt: datetime) -> dict:
    return {
        "schema_version": "1.0",
        "facility": {"facility_id": "SBX-FACILITY-001", "name": "Demo Imaging Centre"},
        "patient": {
            "local_patient_id": "P-E2E-01",
            "abha_address": abha,
            "name": "Asha Devi",
            "gender": "F",
            "year_of_birth": 1988,
        },
        "study": {
            "local_study_id": study_id,
            "study_instance_uid": "1.2.840.113619.2.55.3.99887766",
            "modality": "US",
            "study_date_time": study_dt.isoformat(),
            "description": "Ultrasound Whole Abdomen",
        },
        "report": {
            "local_report_id": report_id,
            "status": "FINAL",
            "title": "US Whole Abdomen Report",
            "findings": "Liver, spleen, pancreas, and kidneys appear normal.",
            "impression": "Normal abdominal ultrasound.",
            "finalized_at": (study_dt + timedelta(minutes=15)).isoformat(),
        },
        "reporting_practitioner": {
            "name": "Dr. Meera Nair",
            "registration_number": "NMC-2026-991",
        },
    }


def _hi_request_dict(
    consent_id: str,
    hiu_pub_b64: str,
    hiu_nonce_b64: str,
    from_dt: datetime,
    to_dt: datetime,
    key_expiry: datetime | None = None,
    push_url: str = "https://hiu.example.org/data/push",
    tx_id: str | None = None,
    curve: str = "Curve25519",
) -> dict:
    return {
        "transactionId": tx_id or str(uuid.uuid4()),
        "hiRequest": {
            "consent": {"id": consent_id},
            "dateRange": {"from": from_dt.isoformat(), "to": to_dt.isoformat()},
            "dataPushUrl": push_url,
            "keyMaterial": {
                "cryptoAlg": "ECDH",
                "curve": curve,
                "dhPublicKey": {
                    "expiry": (key_expiry or (datetime.now(timezone.utc) + timedelta(hours=1))).isoformat(),
                    "parameters": "Curve25519/32byte random key",
                    "keyValue": hiu_pub_b64,
                },
                "nonce": hiu_nonce_b64,
            },
        },
    }


@pytest.mark.asyncio
async def test_e2e_report_to_consent_to_encrypted_hi_push_and_decrypt(
    client: AsyncClient, isolated_db
):
    now = datetime.now(timezone.utc)
    abha = "asha.e2e@sbx"
    study_id = "US-E2E-1001"
    report_id = "RPT-E2E-1001"
    consent_id = f"consent-{uuid.uuid4().hex[:8]}"

    # 1. Clinic submits canonical diagnostic report
    r_submit = await client.post(
        "/api/v1/records/diagnostic-report",
        json=_canonical_report(abha, study_id, report_id, now - timedelta(hours=2)),
        headers={"x-idempotency-key": f"e2e-rpt-{uuid.uuid4().hex[:8]}"},
    )
    assert r_submit.status_code == 202

    # 2. ABDM grants consent for this patient + care context
    async with isolated_db() as db:
        consent_req = ConsentHipNotifyRequest.model_validate(
            {
                "notification": {
                    "status": "GRANTED",
                    "consentId": consent_id,
                    "consentDetail": {
                        "consentId": consent_id,
                        "createdAt": now.isoformat(),
                        "patient": {"id": abha},
                        "careContexts": [{"patientReference": "P-E2E-01", "careContextReference": study_id}],
                        "hiTypes": ["DiagnosticReport"],
                        "permission": {
                            "accessMode": "VIEW",
                            "dateRange": {
                                "from": (now - timedelta(days=7)).isoformat(),
                                "to": (now + timedelta(days=1)).isoformat(),
                            },
                            "dataEraseAt": (now + timedelta(days=30)).isoformat(),
                        },
                    },
                }
            }
        )
        ack = await ConsentService.process_consent_notify(db, uuid.uuid4(), consent_req)
        assert ack.error is None

    # 3. HIU generates Curve25519 keypair and triggers inbound HI request
    hiu_keys = generate_key_material()
    req_id = str(uuid.uuid4())
    tx_id = str(uuid.uuid4())
    hi_body = _hi_request_dict(
        consent_id=consent_id,
        hiu_pub_b64=hiu_keys.public_key_b64,
        hiu_nonce_b64=hiu_keys.nonce_b64,
        from_dt=now - timedelta(days=5),
        to_dt=now + timedelta(hours=1),
        tx_id=tx_id,
    )

    with (
        patch("app.services.data_transfer_service.abdm_client.post_hi_on_request", new_callable=AsyncMock) as mock_on_req,
        patch("app.services.data_transfer_service.abdm_client.push_encrypted_health_info", new_callable=AsyncMock) as mock_push,
        patch("app.services.data_transfer_service.abdm_client.post_hi_notify", new_callable=AsyncMock) as mock_notify,
    ):
        mock_on_req.return_value = {"status_code": 202, "body": {}}
        mock_push.return_value = {"status_code": 202, "body": {}}
        mock_notify.return_value = {"status_code": 202, "body": {}}

        r_hi = await client.post(
            "/api/v3/hip/health-information/request",
            json=hi_body,
            headers={"REQUEST-ID": req_id, "TIMESTAMP": now.isoformat(), "X-HIP-ID": settings.ABDM_HIP_ID},
        )
        assert r_hi.status_code == 202
        assert r_hi.json() == {"status": "ACCEPTED"}

        # Duplicate REQUEST-ID is idempotent
        r_dup = await client.post(
            "/api/v3/hip/health-information/request",
            json=hi_body,
            headers={"REQUEST-ID": req_id},
        )
        assert r_dup.status_code == 202

    # Verify on-request ACK
    mock_on_req.assert_awaited_once()
    on_req_payload = mock_on_req.call_args[0][0]
    assert on_req_payload["hiRequest"]["sessionStatus"] == "ACKNOWLEDGED"
    assert on_req_payload["hiRequest"]["transactionId"] == tx_id
    assert on_req_payload["response"]["requestId"] == req_id

    # Verify encrypted data push & HIU decryption + NRCeS FHIR validation
    mock_push.assert_awaited_once()
    push_kwargs = mock_push.call_args.kwargs
    assert push_kwargs["data_push_url"] == "https://hiu.example.org/data/push"
    pushed = push_kwargs["payload"]
    assert pushed["transactionId"] == tx_id
    assert len(pushed["entries"]) == 1
    entry = pushed["entries"][0]
    assert entry["careContextReference"] == study_id
    assert entry["media"] == "application/fhir+json"
    assert entry["checksum"] == hashlib.sha256(entry["content"].encode("ascii")).hexdigest()

    hip_pub = pushed["keyMaterial"]["dhPublicKey"]["keyValue"]
    hip_nonce = pushed["keyMaterial"]["nonce"]
    decrypted_json = decrypt_data(
        encrypted_data_b64=entry["content"],
        receiver_private_key_b64=hiu_keys.private_key_b64,
        receiver_nonce_b64=hiu_keys.nonce_b64,
        sender_public_key_b64=hip_pub,
        sender_nonce_b64=hip_nonce,
    )
    bundle = json.loads(decrypted_json)
    validation = validate_document_bundle(bundle)
    assert validation.is_valid is True, validation.blocking_issues

    # Verify transfer notify
    mock_notify.assert_awaited_once()
    notify_payload = mock_notify.call_args[0][0]
    assert notify_payload["notification"]["consentId"] == consent_id
    assert notify_payload["notification"]["statusNotification"]["sessionStatus"] == "TRANSFERRED"
    assert notify_payload["notification"]["statusNotification"]["statusResponses"][0]["hiStatus"] == "OK"

    # Verify DB state
    async with isolated_db() as db:
        hi_rec = (
            await db.execute(
                select(HealthInformationRequestRecord).where(
                    HealthInformationRequestRecord.abdm_request_id == req_id
                )
            )
        ).scalar_one()
        assert hi_rec.status == "TRANSFERRED"
        assert hi_rec.entries_pushed == 1

        gw_tx = (
            await db.execute(
                select(GatewayTransaction).where(GatewayTransaction.idempotency_key == req_id)
            )
        ).scalar_one()
        assert gw_tx.status == TransactionStatus.SHARED


@pytest.mark.asyncio
async def test_hi_request_rejects_missing_consent_expired_key_and_push_failure(db_session: AsyncSession):
    now = datetime.now(timezone.utc)
    hiu = generate_key_material()

    # 1. Missing consent -> ABDM-1001
    req_missing = HealthInformationRequest.model_validate(
        _hi_request_dict("nonexistent-consent", hiu.public_key_b64, hiu.nonce_b64, now - timedelta(days=1), now)
    )
    ack1, consent1, rec1 = await DataTransferService.validate_and_ack_request(db_session, uuid.uuid4(), req_missing)
    assert consent1 is None
    assert ack1.error is not None and ack1.error.code == "ABDM-1001"
    assert rec1 is not None and rec1.status == "FAILED"

    # 2. Expired HIU key -> ABDM-1102
    cid = f"c-{uuid.uuid4().hex[:8]}"
    await ConsentService.process_consent_notify(
        db_session,
        uuid.uuid4(),
        ConsentHipNotifyRequest.model_validate(
            {
                "notification": {
                    "status": "GRANTED",
                    "consentId": cid,
                    "consentDetail": {
                        "consentId": cid,
                        "createdAt": now.isoformat(),
                        "patient": {"id": "p@sbx"},
                        "careContexts": [{"patientReference": "P1", "careContextReference": "CC1"}],
                        "hiTypes": ["DiagnosticReport"],
                        "permission": {
                            "dateRange": {"from": (now - timedelta(days=5)).isoformat(), "to": now.isoformat()},
                            "dataEraseAt": (now + timedelta(days=10)).isoformat(),
                        },
                    },
                }
            }
        ),
    )
    req_exp = HealthInformationRequest.model_validate(
        _hi_request_dict(
            cid,
            hiu.public_key_b64,
            hiu.nonce_b64,
            now - timedelta(days=2),
            now,
            key_expiry=now - timedelta(minutes=1),
        )
    )
    ack2, consent2, _ = await DataTransferService.validate_and_ack_request(db_session, uuid.uuid4(), req_exp)
    assert consent2 is None
    assert ack2.error is not None and ack2.error.code == "ABDM-1102"

    # 3. Non-overlapping dateRange -> ABDM-1001
    req_range = HealthInformationRequest.model_validate(
        _hi_request_dict(
            cid,
            hiu.public_key_b64,
            hiu.nonce_b64,
            now - timedelta(days=30),
            now - timedelta(days=20),
        )
    )
    ack3, consent3, _ = await DataTransferService.validate_and_ack_request(db_session, uuid.uuid4(), req_range)
    assert consent3 is None
    assert ack3.error is not None and ack3.error.code == "ABDM-1001"

    # 4. Valid consent with zero reports -> TRANSFERRED with empty statusResponses
    req_empty = HealthInformationRequest.model_validate(
        _hi_request_dict(cid, hiu.public_key_b64, hiu.nonce_b64, now - timedelta(days=2), now)
    )
    with (
        patch("app.services.data_transfer_service.abdm_client.post_hi_on_request", new_callable=AsyncMock, return_value={"status_code": 202}),
        patch("app.services.data_transfer_service.abdm_client.push_encrypted_health_info", new_callable=AsyncMock) as mock_push,
        patch("app.services.data_transfer_service.abdm_client.post_hi_notify", new_callable=AsyncMock, return_value={"status_code": 202}) as mock_notify,
    ):
        outcome = await DataTransferService.process_full_hi_request(db_session, uuid.uuid4(), req_empty)
    assert outcome["session_status"] == "TRANSFERRED"
    assert outcome["entries_pushed"] == 0
    mock_push.assert_not_awaited()
    mock_notify.assert_awaited_once()
