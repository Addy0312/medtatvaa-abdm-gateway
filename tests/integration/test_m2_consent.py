# tests/integration/test_m2_consent.py
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v3.consent import _handle_consent_notify_background
from app.core.database import AsyncSessionLocal, Base, engine
from app.main import app
from app.models.entities import ConsentArtefactRecord, GatewayTransaction
from app.schemas.abdm.consent import ConsentHipNotifyRequest
from app.services.consent_service import ConsentService

CONSENT_NOTIFY_PATH = "/api/v3/consent/request/hip/notify"


@pytest.fixture(autouse=True)
async def ensure_tables():
    """Ensure consent_artefacts and other tables exist in SQLite before running tests."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest.fixture
async def db_session():
    async with AsyncSessionLocal() as session:
        yield session


def _build_grant_payload(
    consent_id: str,
    abha_address: str = "aditya@sbx",
    detail_consent_id: str | None = None,
    data_erase_at: datetime | None = None,
    include_detail: bool = True,
) -> dict:
    now = datetime.now(timezone.utc)
    erase_dt = data_erase_at if data_erase_at is not None else (now + timedelta(days=30))
    notification: dict = {
        "status": "GRANTED",
        "consentId": consent_id,
        "signature": "mock-abdm-signature",
        "grantAcknowledgement": False,
    }
    if include_detail:
        notification["consentDetail"] = {
            "schemaVersion": "v3",
            "consentId": detail_consent_id if detail_consent_id is not None else consent_id,
            "createdAt": now.isoformat(),
            "patient": {"id": abha_address},
            "careContexts": [
                {
                    "patientReference": "PAT-101",
                    "careContextReference": "STUDY-USG-001",
                }
            ],
            "purpose": {"text": "Care Management", "code": "CAREMGT"},
            "hip": {"id": "MEDTATVAA_HIP_01", "name": "Medtatvaa Diagnostics"},
            "hiu": {"id": "HIU_01", "name": "Partner Hospital"},
            "consentManager": {"id": "sbx"},
            "hiTypes": ["DiagnosticReport"],
            "permission": {
                "accessMode": "VIEW",
                "dateRange": {
                    "from": (now - timedelta(days=365)).isoformat(),
                    "to": now.isoformat(),
                },
                "dataEraseAt": erase_dt.isoformat(),
                "frequency": {"unit": "HOUR", "value": 1, "repeats": 0},
            },
        }
    return {"notification": notification}


@pytest.mark.asyncio
async def test_inbound_consent_notify_returns_202(client: AsyncClient):
    consent_id = str(uuid4())
    req_id = str(uuid4())
    payload = _build_grant_payload(consent_id)

    with patch("app.api.v3.consent._handle_consent_notify_background", new=AsyncMock()):
        response = await client.post(
            CONSENT_NOTIFY_PATH,
            json=payload,
            headers={"REQUEST-ID": req_id},
        )

    assert response.status_code == 202
    assert response.json() == {"status": "ACCEPTED"}


@pytest.mark.asyncio
async def test_missing_or_invalid_request_id_returns_422(client: AsyncClient):
    consent_id = str(uuid4())
    payload = _build_grant_payload(consent_id)

    missing_resp = await client.post(CONSENT_NOTIFY_PATH, json=payload)
    assert missing_resp.status_code == 422

    invalid_resp = await client.post(
        CONSENT_NOTIFY_PATH,
        json=payload,
        headers={"REQUEST-ID": "not-a-valid-uuid"},
    )
    assert invalid_resp.status_code == 422


@pytest.mark.asyncio
async def test_duplicate_request_id_is_idempotent(client: AsyncClient):
    consent_id = str(uuid4())
    req_id = str(uuid4())
    payload = _build_grant_payload(consent_id)
    bg_mock = AsyncMock()

    with patch("app.api.v3.consent._handle_consent_notify_background", new=bg_mock):
        first = await client.post(CONSENT_NOTIFY_PATH, json=payload, headers={"REQUEST-ID": req_id})
        second = await client.post(CONSENT_NOTIFY_PATH, json=payload, headers={"REQUEST-ID": req_id})

    assert first.status_code == 202
    assert second.status_code == 202
    assert second.json() == {"status": "ACCEPTED"}
    assert bg_mock.call_count == 1


@pytest.mark.asyncio
async def test_cross_operation_idempotency_key_returns_409(client: AsyncClient, db_session: AsyncSession):
    req_id = str(uuid4())
    db_session.add(
        GatewayTransaction(
            operation_type="OTHER_OPERATION",
            status="CREATED",
            abdm_request_id=req_id,
            idempotency_key=req_id,
        )
    )
    await db_session.commit()

    payload = _build_grant_payload(str(uuid4()))
    response = await client.post(CONSENT_NOTIFY_PATH, json=payload, headers={"REQUEST-ID": req_id})
    assert response.status_code == 409


@pytest.mark.asyncio
async def test_consent_grant_and_active_validation(db_session: AsyncSession):
    consent_id = str(uuid4())
    req_id = uuid4()
    abha = f"consent_{uuid4().hex[:6]}@sbx"
    raw_payload = _build_grant_payload(consent_id, abha)

    req = ConsentHipNotifyRequest.model_validate(raw_payload)
    on_notify = await ConsentService.process_consent_notify(db_session, req_id, req)

    assert on_notify.error is None
    assert on_notify.acknowledgement is not None
    assert on_notify.acknowledgement.status == "OK"
    assert on_notify.acknowledgement.consentId == consent_id
    assert on_notify.response.requestId == req_id

    record = (
        await db_session.execute(
            select(ConsentArtefactRecord).where(ConsentArtefactRecord.consent_id == consent_id)
        )
    ).scalar_one_or_none()
    assert record is not None
    assert record.status == "GRANTED"
    assert record.abha_address == abha

    active = await ConsentService.get_valid_consent(db_session, consent_id)
    assert active is not None


@pytest.mark.asyncio
async def test_consent_revocation_blocks_access(db_session: AsyncSession):
    consent_id = str(uuid4())
    grant_req = ConsentHipNotifyRequest.model_validate(_build_grant_payload(consent_id))
    await ConsentService.process_consent_notify(db_session, uuid4(), grant_req)

    revoke_payload = {
        "notification": {
            "status": "REVOKED",
            "consentId": consent_id,
        }
    }
    revoke_req = ConsentHipNotifyRequest.model_validate(revoke_payload)
    on_notify = await ConsentService.process_consent_notify(db_session, uuid4(), revoke_req)

    assert on_notify.error is None
    assert on_notify.acknowledgement is not None
    assert on_notify.acknowledgement.status == "OK"

    active = await ConsentService.get_valid_consent(db_session, consent_id)
    assert active is None


@pytest.mark.asyncio
async def test_revoke_unknown_consent_returns_abdm_1001(db_session: AsyncSession):
    revoke_payload = {
        "notification": {
            "status": "REVOKED",
            "consentId": "non-existent-consent-999",
        }
    }
    revoke_req = ConsentHipNotifyRequest.model_validate(revoke_payload)
    on_notify = await ConsentService.process_consent_notify(db_session, uuid4(), revoke_req)

    assert on_notify.acknowledgement is None
    assert on_notify.error is not None
    assert on_notify.error.code == "ABDM-1001"
    assert on_notify.error.message == "No data found"


@pytest.mark.asyncio
async def test_denied_and_requested_acknowledged_without_grant(db_session: AsyncSession):
    denied_id = str(uuid4())
    denied_req = ConsentHipNotifyRequest.model_validate(
        {"notification": {"status": "DENIED", "consentId": denied_id}}
    )
    denied_res = await ConsentService.process_consent_notify(db_session, uuid4(), denied_req)
    assert denied_res.error is None
    assert denied_res.acknowledgement is not None
    assert denied_res.acknowledgement.status == "OK"
    assert await ConsentService.get_valid_consent(db_session, denied_id) is None

    denied_rec = (
        await db_session.execute(
            select(ConsentArtefactRecord).where(ConsentArtefactRecord.consent_id == denied_id)
        )
    ).scalar_one_or_none()
    assert denied_rec is None

    requested_id = str(uuid4())
    requested_req = ConsentHipNotifyRequest.model_validate(
        {"notification": {"status": "REQUESTED", "consentId": requested_id}}
    )
    requested_res = await ConsentService.process_consent_notify(db_session, uuid4(), requested_req)
    assert requested_res.error is None
    assert requested_res.acknowledgement is not None
    assert requested_res.acknowledgement.status == "OK"

    requested_rec = (
        await db_session.execute(
            select(ConsentArtefactRecord).where(ConsentArtefactRecord.consent_id == requested_id)
        )
    ).scalar_one_or_none()
    assert requested_rec is None


@pytest.mark.asyncio
async def test_consent_id_mismatch_and_missing_detail_rejected(db_session: AsyncSession):
    consent_id = str(uuid4())
    mismatch_req = ConsentHipNotifyRequest.model_validate(
        _build_grant_payload(consent_id, detail_consent_id=str(uuid4()))
    )
    mismatch_res = await ConsentService.process_consent_notify(db_session, uuid4(), mismatch_req)
    assert mismatch_res.acknowledgement is None
    assert mismatch_res.error is not None
    assert await ConsentService.get_valid_consent(db_session, consent_id) is None

    no_detail_req = ConsentHipNotifyRequest.model_validate(
        _build_grant_payload(consent_id, include_detail=False)
    )
    no_detail_res = await ConsentService.process_consent_notify(db_session, uuid4(), no_detail_req)
    assert no_detail_res.acknowledgement is None
    assert no_detail_res.error is not None
    assert await ConsentService.get_valid_consent(db_session, consent_id) is None


@pytest.mark.asyncio
async def test_expired_data_erase_at_makes_consent_invalid(db_session: AsyncSession):
    consent_id = str(uuid4())
    past_erase = datetime.now(timezone.utc) - timedelta(hours=2)
    req = ConsentHipNotifyRequest.model_validate(
        _build_grant_payload(consent_id, data_erase_at=past_erase)
    )
    res = await ConsentService.process_consent_notify(db_session, uuid4(), req)
    assert res.error is None
    assert await ConsentService.get_valid_consent(db_session, consent_id) is None


@pytest.mark.asyncio
async def test_unknown_status_returns_abdm_9999(db_session: AsyncSession):
    req = ConsentHipNotifyRequest.model_validate(
        {"notification": {"status": "UNKNOWN_STATUS", "consentId": str(uuid4())}}
    )
    res = await ConsentService.process_consent_notify(db_session, uuid4(), req)
    assert res.acknowledgement is None
    assert res.error is not None
    assert res.error.code == "ABDM-9999"
    assert res.error.message == "Unsupported consent status"


@pytest.mark.asyncio
async def test_background_handler_dispatches_v3_on_notify():
    consent_id = str(uuid4())
    inbound_req_id = uuid4()
    req_model = ConsentHipNotifyRequest.model_validate(_build_grant_payload(consent_id))

    with patch(
        "app.services.consent_service.abdm_client.post_consent_on_notify",
        new=AsyncMock(return_value={"status_code": 202, "body": {}}),
    ) as post_mock:
        await _handle_consent_notify_background(inbound_req_id, req_model)

    assert post_mock.call_count == 1
    dispatched_body = post_mock.call_args[0][0]
    assert dispatched_body["response"]["requestId"] == str(inbound_req_id)
    assert "requestId" not in dispatched_body
    assert "timestamp" not in dispatched_body
    assert dispatched_body["acknowledgement"]["consentId"] == consent_id
