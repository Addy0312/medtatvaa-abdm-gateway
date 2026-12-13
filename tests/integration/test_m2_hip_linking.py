# tests/integration/test_m2_hip_linking.py
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.v3 import hip_linking as v3_hip_linking
from app.core.database import Base, get_db
from app.core.exceptions import AbhaInvalidException
from app.main import app
from app.models.entities import (
    CareContextRecord,
    GatewayTransaction,
    LinkToken,
    TransactionStatus,
)
from app.schemas.abdm.hip_linking import (
    CallbackErrorDetail,
    CallbackResponseRef,
    HipLinkTriggerRequest,
    OnCareContextCallback,
    OnGenerateTokenCallback,
)
from app.services.hip_linking_service import HipLinkingService


@pytest.fixture
async def test_session_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture
async def db_session(test_session_factory) -> AsyncSession:
    async with test_session_factory() as session:
        yield session


@pytest.fixture
async def client(test_session_factory):
    async def _override_get_db():
        async with test_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_trigger_endpoint_202_and_validations(client: AsyncClient, db_session: AsyncSession):
    suffix = uuid4().hex[:6]
    abha = f"pat_{suffix}@sbx"
    pid = f"PAT-{suffix}"
    ref = f"CTX-{suffix}"

    db_session.add(
        CareContextRecord(
            local_patient_id=pid,
            abha_address=abha,
            care_context_reference=ref,
            display_name="Chest X-Ray",
            is_linked=0,
        )
    )
    await db_session.commit()

    captured: dict[str, Any] = {}

    async def _fake_gen(payload: dict[str, Any], request_id: str | None = None):
        captured["payload"] = payload
        captured["request_id"] = request_id
        return {"status_code": 202, "body": {}, "request_id": request_id}

    with patch("app.services.hip_linking_service.abdm_client.generate_link_token", new=AsyncMock(side_effect=_fake_gen)):
        resp = await client.post(
            "/api/v1/care-contexts/hip-link",
            json={
                "abha_address": abha,
                "abha_number": "1234-5678-9012-34",
                "local_patient_id": pid,
                "patient_name": "Aarav Sharma",
                "gender": "M",
                "year_of_birth": 1992,
                "care_context_references": [ref],
            },
        )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "PENDING"
    assert "gateway_transaction_id" in body
    assert captured["payload"]["abhaNumber"] == "12345678901234"
    assert captured["request_id"] is not None

    # Bad gender -> 422
    bad_gender = await client.post(
        "/api/v1/care-contexts/hip-link",
        json={
            "abha_address": abha,
            "local_patient_id": pid,
            "patient_name": "Aarav Sharma",
            "gender": "X",
            "year_of_birth": 1992,
            "care_context_references": [ref],
        },
    )
    assert bad_gender.status_code == 422

    # Bad year -> 422
    bad_year = await client.post(
        "/api/v1/care-contexts/hip-link",
        json={
            "abha_address": abha,
            "local_patient_id": pid,
            "patient_name": "Aarav Sharma",
            "gender": "F",
            "year_of_birth": 1850,
            "care_context_references": [ref],
        },
    )
    assert bad_year.status_code == 422

    # Missing care contexts -> AbhaInvalidException (404)
    with pytest.raises(AbhaInvalidException):
        await HipLinkingService.initiate_hip_link(
            db_session,
            HipLinkTriggerRequest(
                abha_address=f"missing_{suffix}@sbx",
                local_patient_id=pid,
                patient_name="Aarav Sharma",
                gender="F",
                year_of_birth=1990,
                care_context_references=["UNKNOWN-REF"],
            ),
        )


@pytest.mark.asyncio
async def test_full_v3_pipeline_and_token_not_logged(db_session: AsyncSession, caplog):
    suffix = uuid4().hex[:6]
    abha = f"pipe_{suffix}@sbx"
    pid = f"PAT-{suffix}"
    ref1 = f"LAB-{suffix}-1"
    ref2 = f"LAB-{suffix}-2"
    secret_link_token = f"super-secret-jwt-{uuid4().hex}"

    db_session.add_all(
        [
            CareContextRecord(
                local_patient_id=pid,
                abha_address=abha,
                care_context_reference=ref1,
                display_name="CBC Report",
                is_linked=0,
            ),
            CareContextRecord(
                local_patient_id=pid,
                abha_address=abha,
                care_context_reference=ref2,
                display_name="Lipid Panel",
                is_linked=0,
            ),
        ]
    )
    await db_session.commit()

    gen_calls: list[tuple[dict[str, Any], str | None]] = []
    link_calls: list[tuple[dict[str, Any], str, str | None]] = []

    async def _fake_gen(payload: dict[str, Any], request_id: str | None = None):
        gen_calls.append((payload, request_id))
        return {"status_code": 202, "body": {}, "request_id": request_id}

    async def _fake_link(payload: dict[str, Any], link_token: str, request_id: str | None = None):
        link_calls.append((payload, link_token, request_id))
        return {"status_code": 202, "body": {}, "request_id": request_id}

    caplog.set_level(logging.INFO)
    with (
        patch("app.services.hip_linking_service.abdm_client.generate_link_token", new=AsyncMock(side_effect=_fake_gen)),
        patch("app.services.hip_linking_service.abdm_client.link_care_contexts", new=AsyncMock(side_effect=_fake_link)),
    ):
        tx_id = await HipLinkingService.initiate_hip_link(
            db_session,
            HipLinkTriggerRequest(
                abha_address=abha,
                abha_number="98765432101234",
                local_patient_id=pid,
                patient_name="Meera Nair",
                gender="F",
                year_of_birth=1988,
                care_context_references=[ref1, ref2],
            ),
        )
        assert tx_id
        assert len(gen_calls) == 1
        sent_payload, sent_req_id = gen_calls[0]
        assert sent_req_id is not None
        assert sent_payload["abhaAddress"] == abha

        # Verify request_id was stored BEFORE outbound call returned
        stored_tx = (
            await db_session.execute(
                select(GatewayTransaction).where(GatewayTransaction.abdm_request_id == sent_req_id)
            )
        ).scalar_one()
        assert stored_tx.operation_type == "HIP_TOKEN_GENERATE"

        await HipLinkingService.handle_on_generate_token(
            db_session,
            OnGenerateTokenCallback(
                abhaAddress=abha,
                linkToken=secret_link_token,
                response=CallbackResponseRef(requestId=sent_req_id),
            ),
        )

    assert secret_link_token not in caplog.text

    token_row = (
        await db_session.execute(select(LinkToken).where(LinkToken.abha_address == abha))
    ).scalar_one()
    assert token_row.link_token == secret_link_token

    assert len(link_calls) == 1
    link_payload, passed_token, link_req_id = link_calls[0]
    assert passed_token == secret_link_token
    assert link_req_id is not None
    assert link_payload["patient"][0]["count"] == 2
    assert len(link_payload["patient"][0]["careContexts"]) == 2

    await HipLinkingService.handle_on_carecontext(
        db_session,
        OnCareContextCallback(
            abhaAddress=abha,
            status="Successfully Linked care context",
            response=CallbackResponseRef(requestId=link_req_id),
        ),
    )

    c1 = (
        await db_session.execute(
            select(CareContextRecord).where(
                CareContextRecord.abha_address == abha,
                CareContextRecord.care_context_reference == ref1,
            )
        )
    ).scalar_one()
    c2 = (
        await db_session.execute(
            select(CareContextRecord).where(
                CareContextRecord.abha_address == abha,
                CareContextRecord.care_context_reference == ref2,
            )
        )
    ).scalar_one()
    assert c1.is_linked == 1
    assert c2.is_linked == 1


@pytest.mark.asyncio
async def test_existing_valid_token_skips_generate_and_expired_regenerates(db_session: AsyncSession):
    suffix = uuid4().hex[:6]
    abha_valid = f"valid_{suffix}@sbx"
    abha_exp = f"exp_{suffix}@sbx"
    pid = f"PAT-{suffix}"
    ref_valid = f"R-VAL-{suffix}"
    ref_exp = f"R-EXP-{suffix}"
    now = datetime.now(timezone.utc)

    db_session.add_all(
        [
            CareContextRecord(
                local_patient_id=pid,
                abha_address=abha_valid,
                care_context_reference=ref_valid,
                display_name="ECG",
                is_linked=0,
            ),
            CareContextRecord(
                local_patient_id=pid,
                abha_address=abha_exp,
                care_context_reference=ref_exp,
                display_name="MRI",
                is_linked=0,
            ),
            LinkToken(
                abha_address=abha_valid,
                link_token="cached-valid-token",
                expires_at=now + timedelta(days=30),
            ),
            LinkToken(
                abha_address=abha_exp,
                link_token="old-expired-token",
                expires_at=now - timedelta(days=1),
            ),
        ]
    )
    await db_session.commit()

    gen_mock = AsyncMock(side_effect=lambda payload, request_id=None: {"status_code": 202, "request_id": request_id})
    link_mock = AsyncMock(side_effect=lambda payload, link_token, request_id=None: {"status_code": 202, "request_id": request_id})

    with (
        patch("app.services.hip_linking_service.abdm_client.generate_link_token", new=gen_mock),
        patch("app.services.hip_linking_service.abdm_client.link_care_contexts", new=link_mock),
    ):
        await HipLinkingService.initiate_hip_link(
            db_session,
            HipLinkTriggerRequest(
                abha_address=abha_valid,
                local_patient_id=pid,
                patient_name="Valid Token Patient",
                gender="O",
                year_of_birth=1995,
                care_context_references=[ref_valid],
            ),
        )
        assert gen_mock.await_count == 0
        assert link_mock.await_count == 1
        assert link_mock.await_args.kwargs["link_token"] == "cached-valid-token"

        await HipLinkingService.initiate_hip_link(
            db_session,
            HipLinkTriggerRequest(
                abha_address=abha_exp,
                local_patient_id=pid,
                patient_name="Expired Token Patient",
                gender="D",
                year_of_birth=1985,
                care_context_references=[ref_exp],
            ),
        )
        assert gen_mock.await_count == 1


@pytest.mark.asyncio
async def test_error_callback_failure_and_abdm_1038_deletes_token(db_session: AsyncSession):
    suffix = uuid4().hex[:6]
    abha_err = f"err_{suffix}@sbx"
    abha_1038 = f"t1038_{suffix}@sbx"
    pid = f"PAT-{suffix}"
    ref1 = f"REF1-{suffix}"
    ref2 = f"REF2-{suffix}"
    now = datetime.now(timezone.utc)

    db_session.add_all(
        [
            CareContextRecord(
                local_patient_id=pid,
                abha_address=abha_err,
                care_context_reference=ref1,
                display_name="CT Scan",
                is_linked=0,
            ),
            CareContextRecord(
                local_patient_id=pid,
                abha_address=abha_1038,
                care_context_reference=ref2,
                display_name="Blood Sugar",
                is_linked=0,
            ),
            LinkToken(
                abha_address=abha_1038,
                link_token="mismatched-token",
                expires_at=now + timedelta(days=90),
            ),
        ]
    )
    await db_session.commit()

    captured_gen_id: list[str] = []

    async def _fake_gen(payload: dict[str, Any], request_id: str | None = None):
        captured_gen_id.append(request_id or "")
        return {"status_code": 202, "request_id": request_id}

    with patch("app.services.hip_linking_service.abdm_client.generate_link_token", new=AsyncMock(side_effect=_fake_gen)):
        gen_tx_id = await HipLinkingService.initiate_hip_link(
            db_session,
            HipLinkTriggerRequest(
                abha_address=abha_err,
                local_patient_id=pid,
                patient_name="Error Patient",
                gender="T",
                year_of_birth=1991,
                care_context_references=[ref1],
            ),
        )
        await HipLinkingService.handle_on_generate_token(
            db_session,
            OnGenerateTokenCallback(
                abhaAddress=abha_err,
                requestId=captured_gen_id[0],
                error=CallbackErrorDetail(code="ABDM-1051", message="Invalid ABHA"),
            ),
        )

    tx_err = (
        await db_session.execute(
            select(GatewayTransaction).where(GatewayTransaction.gateway_transaction_id == gen_tx_id)
        )
    ).scalar_one()
    ctx_err = (
        await db_session.execute(
            select(CareContextRecord).where(
                CareContextRecord.abha_address == abha_err,
                CareContextRecord.care_context_reference == ref1,
            )
        )
    ).scalar_one()
    assert tx_err.status == TransactionStatus.FAILED_FINAL
    assert tx_err.last_error_code == "ABDM-1051"
    assert ctx_err.is_linked == 0

    # Test ABDM-1038 on carecontext callback deletes stored token
    link_req_id = str(uuid4())
    db_session.add(
        GatewayTransaction(
            idempotency_key=f"cc-{link_req_id}",
            abdm_request_id=link_req_id,
            operation_type="HIP_LINK_CARECONTEXT",
            status=TransactionStatus.PENDING,
        )
    )
    await db_session.commit()

    await HipLinkingService.handle_on_carecontext(
        db_session,
        OnCareContextCallback(
            abhaAddress=abha_1038,
            status="Failed to link care context",
            requestId=link_req_id,
            error=CallbackErrorDetail(code="ABDM-1038", message="Token mismatch"),
        ),
    )

    remaining_token = (
        await db_session.execute(select(LinkToken).where(LinkToken.abha_address == abha_1038))
    ).scalar_one_or_none()
    assert remaining_token is None


@pytest.mark.asyncio
async def test_callback_headers_idempotency_unknown_and_503(
    client: AsyncClient,
    db_session: AsyncSession,
    test_session_factory,
    caplog,
):
    # Missing / invalid REQUEST-ID header -> 422
    r_missing = await client.post("/api/v3/hip/token/on-generate-token", json={})
    assert r_missing.status_code == 422

    r_invalid = await client.post(
        "/api/v3/link/on_carecontext",
        headers={"REQUEST-ID": "not-a-uuid"},
        json={},
    )
    assert r_invalid.status_code == 422

    # Duplicate callback idempotency (identical body -> 200, mutated body -> 409) & cross-operation 409
    cb_req_id = str(uuid4())
    same_body = {"abhaAddress": "dup@sbx", "linkToken": "tok-1", "requestId": str(uuid4())}
    with patch.object(v3_hip_linking, "AsyncSessionLocal", test_session_factory):
        r1 = await client.post(
            "/api/v3/hip/token/on-generate-token",
            headers={"REQUEST-ID": cb_req_id},
            json=same_body,
        )
        assert r1.status_code == 200
        assert r1.json() == {"status": "ACCEPTED"}

        r2 = await client.post(
            "/api/v3/hip/token/on-generate-token",
            headers={"REQUEST-ID": cb_req_id},
            json=same_body,
        )
        assert r2.status_code == 200
        assert r2.json() == {"status": "ACCEPTED"}

        r_mutated = await client.post(
            "/api/v3/hip/token/on-generate-token",
            headers={"REQUEST-ID": cb_req_id},
            json={"abhaAddress": "dup@sbx", "linkToken": "tok-DIFFERENT", "requestId": str(uuid4())},
        )
        assert r_mutated.status_code == 409

        r_conflict = await client.post(
            "/api/v3/link/on_carecontext",
            headers={"REQUEST-ID": cb_req_id},
            json={"abhaAddress": "dup@sbx", "status": "Failed to link care context"},
        )
        assert r_conflict.status_code == 409

    # Unknown correlation id ignored without error
    caplog.set_level(logging.WARNING)
    await HipLinkingService.handle_on_generate_token(
        db_session,
        OnGenerateTokenCallback(abhaAddress="unknown@sbx", linkToken="tok", requestId=str(uuid4())),
    )
    await HipLinkingService.handle_on_carecontext(
        db_session,
        OnCareContextCallback(abhaAddress="unknown@sbx", status="Failed to link care context", requestId=str(uuid4())),
    )

    # Outbound 503 -> FAILED_RETRYABLE
    suffix = uuid4().hex[:6]
    abha_503 = f"s503_{suffix}@sbx"
    pid = f"PAT-{suffix}"
    ref = f"R503-{suffix}"
    db_session.add(
        CareContextRecord(
            local_patient_id=pid,
            abha_address=abha_503,
            care_context_reference=ref,
            display_name="Echo",
            is_linked=0,
        )
    )
    await db_session.commit()

    with patch(
        "app.services.hip_linking_service.abdm_client.generate_link_token",
        new=AsyncMock(return_value={"status_code": 503, "error": "Service Unavailable"}),
    ):
        tx_503_id = await HipLinkingService.initiate_hip_link(
            db_session,
            HipLinkTriggerRequest(
                abha_address=abha_503,
                local_patient_id=pid,
                patient_name="Retry Patient",
                gender="U",
                year_of_birth=2000,
                care_context_references=[ref],
            ),
        )

    tx_503 = (
        await db_session.execute(
            select(GatewayTransaction).where(GatewayTransaction.gateway_transaction_id == tx_503_id)
        )
    ).scalar_one()
    assert tx_503.status == TransactionStatus.FAILED_RETRYABLE
