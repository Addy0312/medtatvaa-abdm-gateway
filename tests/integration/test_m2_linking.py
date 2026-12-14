# tests/integration/test_m2_linking.py
from typing import AsyncGenerator
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.v3.linking import router as linking_router
from app.core.config import settings
from app.core.database import Base, get_db
from app.models.entities import CareContextRecord, GatewayTransaction, LinkSession, TransactionStatus
from app.schemas.abdm.linking import (
    CareContextRef,
    LinkConfirmRequest,
    LinkConfirmationQuery,
    LinkInitRequest,
    PatientLinkInitQuery,
)
from app.services.linking_service import LinkingService


def _v3_headers(request_id: str | None = None) -> dict[str, str]:
    return {
        "REQUEST-ID": request_id or str(uuid4()),
        "TIMESTAMP": "2026-12-05T10:00:00.000Z",
        "X-HIP-ID": settings.ABDM_HIP_ID,
    }


def _init_body(abha_address: str = "aditya@sbx", ref_num: str = "PAT-101", cc_ref: str = "STUDY-USG-001") -> dict:
    return {
        "transactionId": str(uuid4()),
        "abhaAddress": abha_address,
        "patient": {
            "referenceNumber": ref_num,
            "display": "Aditya",
            "careContexts": [{"referenceNumber": cc_ref, "display": "USG"}],
            "hiType": "DiagnosticReport",
            "count": 1,
        },
    }


def _confirm_body(link_ref: str = "LR-SAMPLE123", token: int | str = 123456) -> dict:
    return {
        "confirmation": {
            "linkRefNumber": link_ref,
            "token": token,
        }
    }


@pytest_asyncio.fixture
async def isolated_linking_db() -> AsyncGenerator[tuple[AsyncSession, async_sessionmaker[AsyncSession]], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(
        bind=engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        class_=AsyncSession,
    )
    async with session_factory() as session:
        yield session, session_factory

    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(isolated_linking_db) -> AsyncGenerator[AsyncSession, None]:
    session, _ = isolated_linking_db
    yield session


@pytest_asyncio.fixture
async def linking_client(isolated_linking_db) -> AsyncGenerator[AsyncClient, None]:
    _, session_factory = isolated_linking_db
    app = FastAPI()
    app.include_router(linking_router)

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest.mark.asyncio
async def test_inbound_link_init_and_confirm_headers_and_idempotency(
    linking_client: AsyncClient,
    db_session: AsyncSession,
):
    assert (await linking_client.post("/api/v3/hip/link/care-context/init", json=_init_body())).status_code == 422
    assert (
        await linking_client.post(
            "/api/v3/hip/link/care-context/init",
            headers={"REQUEST-ID": "bad-uuid"},
            json=_init_body(),
        )
    ).status_code == 422
    assert (await linking_client.post("/api/v3/hip/link/care-context/confirm", json=_confirm_body())).status_code == 422

    init_req_id = str(uuid4())
    init_body_once = _init_body()
    with patch("app.api.v3.linking._handle_link_init_background", new_callable=AsyncMock) as mock_bg:
        r1 = await linking_client.post(
            "/api/v3/hip/link/care-context/init",
            headers=_v3_headers(init_req_id),
            json=init_body_once,
        )
        r2 = await linking_client.post(
            "/api/v3/hip/link/care-context/init",
            headers=_v3_headers(init_req_id),
            json=init_body_once,
        )
        assert r1.status_code == 202
        assert r1.json() == {"status": "ACCEPTED"}
        assert r2.status_code == 202
        assert mock_bg.call_count == 1
        r_mutated = await linking_client.post(
            "/api/v3/hip/link/care-context/init",
            headers=_v3_headers(init_req_id),
            json=_init_body(),
        )
        assert r_mutated.status_code == 409

    confirm_req_id = str(uuid4())
    with patch("app.api.v3.linking._handle_link_confirm_background", new_callable=AsyncMock) as mock_bg_c:
        c1 = await linking_client.post(
            "/api/v3/hip/link/care-context/confirm",
            headers=_v3_headers(confirm_req_id),
            json=_confirm_body(token=12345),
        )
        c2 = await linking_client.post(
            "/api/v3/hip/link/care-context/confirm",
            headers=_v3_headers(confirm_req_id),
            json=_confirm_body(token="012345"),
        )
        assert c1.status_code == 202
        assert c1.json() == {"status": "ACCEPTED"}
        assert c2.status_code == 202
        assert mock_bg_c.call_count == 1

    conflict_req_id = str(uuid4())
    db_session.add(
        GatewayTransaction(
            gateway_transaction_id="gw_conflict_init_1",
            idempotency_key=conflict_req_id,
            abdm_request_id=conflict_req_id,
            operation_type="CARE_CONTEXT_DISCOVER",
            status=TransactionStatus.COMPLETED.value,
            retry_count=0,
        )
    )
    await db_session.commit()
    conflict_res = await linking_client.post(
        "/api/v3/hip/link/care-context/init",
        headers=_v3_headers(conflict_req_id),
        json=_init_body(),
    )
    assert conflict_res.status_code == 409


@pytest.mark.asyncio
async def test_full_linking_lifecycle_success_and_double_confirm_error(
    db_session: AsyncSession,
    monkeypatch,
):
    monkeypatch.setattr(settings, "ENV", "test")
    monkeypatch.setattr(settings, "LINK_OTP_TEST_VALUE", "045678")

    suffix = uuid4().hex[:6]
    abha_address = f"patient_{suffix}@sbx"
    local_pid = f"PAT-{suffix.upper()}"
    study_ref = f"STUDY-{suffix}"

    db_session.add(
        CareContextRecord(
            local_patient_id=local_pid,
            abha_address=abha_address,
            care_context_reference=study_ref,
            display_name="Ultrasound Whole Abdomen",
            is_linked=0,
        )
    )
    await db_session.commit()

    init_req_id = uuid4()
    init_req = LinkInitRequest(
        transactionId=uuid4(),
        abhaAddress=abha_address,
        patient=PatientLinkInitQuery(
            referenceNumber=local_pid,
            careContexts=[CareContextRef(referenceNumber=study_ref)],
        ),
    )
    init_res = await LinkingService.process_link_init(db_session, init_req_id, init_req)
    assert init_res.error is None
    assert init_res.link is not None
    assert init_res.response.requestId == init_req_id
    link_ref_num = init_res.link.referenceNumber

    # Token with missing leading zero (45678 -> "045678") normalises to 6-digit string
    confirm_req = LinkConfirmRequest.model_validate(
        {"confirmation": {"linkRefNumber": link_ref_num, "token": 45678}}
    )
    assert confirm_req.confirmation.token == "045678"

    confirm_req_id = uuid4()
    confirm_res = await LinkingService.process_link_confirm(db_session, confirm_req_id, confirm_req)
    assert confirm_res.error is None
    assert confirm_res.patient is not None
    assert confirm_res.patient.count == 1
    assert confirm_res.patient.hiType == "DiagnosticReport"
    assert confirm_res.patient.careContexts[0].referenceNumber == study_ref
    assert confirm_res.response.requestId == confirm_req_id

    ctx_check = (
        await db_session.execute(
            select(CareContextRecord).where(CareContextRecord.care_context_reference == study_ref)
        )
    ).scalar_one()
    assert ctx_check.is_linked == 1

    # Confirming an already-confirmed link session returns error
    second_confirm = await LinkingService.process_link_confirm(db_session, uuid4(), confirm_req)
    assert second_confirm.patient is None
    assert second_confirm.error is not None


@pytest.mark.asyncio
async def test_init_already_linked_context_returns_error(db_session: AsyncSession):
    suffix = uuid4().hex[:6]
    abha_address = f"linked_{suffix}@sbx"
    study_ref = f"STUDY-LINKED-{suffix}"

    db_session.add(
        CareContextRecord(
            local_patient_id=f"PAT-{suffix}",
            abha_address=abha_address,
            care_context_reference=study_ref,
            display_name="Linked Study",
            is_linked=1,
        )
    )
    await db_session.commit()

    init_req = LinkInitRequest(
        transactionId=uuid4(),
        abhaAddress=abha_address,
        patient=PatientLinkInitQuery(
            referenceNumber=f"PAT-{suffix}",
            careContexts=[CareContextRef(referenceNumber=study_ref)],
        ),
    )
    res = await LinkingService.process_link_init(db_session, uuid4(), init_req)
    assert res.link is None
    assert res.error is not None
    assert res.error.code == "ABDM-1001"


@pytest.mark.asyncio
async def test_otp_brute_force_locks_after_three_attempts_and_rejects_legacy_123456(
    db_session: AsyncSession,
    monkeypatch,
):
    monkeypatch.setattr(settings, "ENV", "test")
    monkeypatch.setattr(settings, "LINK_OTP_TEST_VALUE", None)

    suffix = uuid4().hex[:6]
    abha_address = f"otp_{suffix}@sbx"
    study_ref = f"STUDY-OTP-{suffix}"

    db_session.add(
        CareContextRecord(
            local_patient_id=f"PAT-{suffix}",
            abha_address=abha_address,
            care_context_reference=study_ref,
            display_name="Ultrasound Pelvis",
            is_linked=0,
        )
    )
    await db_session.commit()

    init_req = LinkInitRequest(
        transactionId=uuid4(),
        abhaAddress=abha_address,
        patient=PatientLinkInitQuery(
            referenceNumber=f"PAT-{suffix}",
            careContexts=[CareContextRef(referenceNumber=study_ref)],
        ),
    )
    captured_otp: list[str] = []

    async def _capture_otp(*, mobile_hint: str, otp: str, link_ref: str) -> None:
        captured_otp.append(otp)

    with patch("app.services.linking_service.send_link_otp", side_effect=_capture_otp):
        init_res = await LinkingService.process_link_init(db_session, uuid4(), init_req)
    assert init_res.link is not None
    link_ref_num = init_res.link.referenceNumber

    session_row = (
        await db_session.execute(select(LinkSession).where(LinkSession.link_ref_number == link_ref_num))
    ).scalar_one()
    real_otp = captured_otp[0]
    # Stored OTP must be HMAC-SHA256 hashed, never plaintext
    assert len(session_row.otp) == 64
    assert session_row.otp != real_otp

    # Legacy 123456 is rejected unless it happens to equal real_otp
    legacy_token = "123456" if real_otp != "123456" else "654321"
    for attempt_num in range(1, 4):
        bad_confirm = LinkConfirmRequest(
            confirmation=LinkConfirmationQuery(linkRefNumber=link_ref_num, token=legacy_token)
        )
        res = await LinkingService.process_link_confirm(db_session, uuid4(), bad_confirm)
        assert res.patient is None
        assert res.error is not None
        assert res.error.code == "ABDM-1105"

    # Even with the true OTP, the 4th attempt is locked out after 3 failed attempts
    valid_after_lock = LinkConfirmRequest(
        confirmation=LinkConfirmationQuery(linkRefNumber=link_ref_num, token=real_otp)
    )
    locked_res = await LinkingService.process_link_confirm(db_session, uuid4(), valid_after_lock)
    assert locked_res.patient is None
    assert locked_res.error is not None
    assert locked_res.error.code == "ABDM-1105"

    ctx_check = (
        await db_session.execute(
            select(CareContextRecord).where(CareContextRecord.care_context_reference == study_ref)
        )
    ).scalar_one()
    assert ctx_check.is_linked == 0
