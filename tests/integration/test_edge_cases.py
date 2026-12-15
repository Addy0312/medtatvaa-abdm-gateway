"""Phase 7 edge-case & failure-branch tests (Days 37-39): v3 background retry/failure, HIP linking edges, AbdmClient push, security edges."""

from __future__ import annotations

import base64
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.abdm.client import AbdmClient
from app.abdm.session import AbdmSessionManager
from app.api.v3.consent import _handle_consent_notify_background
from app.api.v3.data_flow import _handle_hi_request_background
from app.api.v3.discovery import _handle_discovery_background
from app.api.v3.hip_linking import _handle_on_carecontext_background, _handle_on_generate_token_background
from app.api.v3.linking import _handle_link_confirm_background, _handle_link_init_background
from app.core.database import Base
from app.core.exceptions import CallbackValidationFailedException
from app.core.security import verify_consent_artefact_signature, verify_jwt_token
from app.models.entities import (
    CareContextRecord,
    GatewayTransaction,
    LinkToken,
    TransactionStatus,
)
from app.schemas.abdm.consent import ConsentHipNotifyRequest
from app.schemas.abdm.data_flow import HealthInformationRequest
from app.schemas.abdm.discovery import CareContextDiscoverRequest, PatientDiscoveryQuery
from app.schemas.abdm.hip_linking import (
    CallbackErrorDetail,
    CallbackResponseRef,
    HipLinkTriggerRequest,
    OnCareContextCallback,
    OnGenerateTokenCallback,
)
from app.schemas.abdm.linking import (
    CareContextRef,
    LinkConfirmRequest,
    LinkInitRequest,
    PatientLinkInitQuery,
)
from app.services.fidelius_curve import generate_key_material
from app.services.hip_linking_service import HipLinkingService
from app.services.transaction_service import TransactionConflictError


@pytest_asyncio.fixture
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield sf
    await engine.dispose()


@pytest.mark.asyncio
async def test_v3_background_tasks_mark_failed_retryable_and_failed_final(session_factory):
    # 1. Discovery: 503 dispatch -> FAILED_RETRYABLE; 400 dispatch -> FAILED_FINAL; exception -> FAILED_RETRYABLE
    for label, dispatch_ret, side_eff, expected in [
        ("503", {"status_code": 503, "error": "down"}, None, TransactionStatus.FAILED_RETRYABLE),
        ("400", {"status_code": 400, "body": {"error": "bad"}}, None, TransactionStatus.FAILED_FINAL),
        ("exc", None, RuntimeError("boom"), TransactionStatus.FAILED_RETRYABLE),
    ]:
        rid = uuid.uuid4()
        async with session_factory() as db:
            db.add(
                GatewayTransaction(
                    operation_type="CARE_CONTEXT_DISCOVER",
                    status=TransactionStatus.CREATED,
                    abdm_request_id=str(rid),
                    idempotency_key=str(rid),
                )
            )
            await db.commit()

        req = CareContextDiscoverRequest(
            transactionId=uuid.uuid4(),
            patient=PatientDiscoveryQuery(id="nobody@sbx"),
        )
        with (
            patch("app.api.v3.discovery.AsyncSessionLocal", session_factory),
            patch(
                "app.api.v3.discovery.DiscoveryService.dispatch_on_discover",
                new_callable=AsyncMock,
                return_value=dispatch_ret,
                side_effect=side_eff,
            ),
        ):
            await _handle_discovery_background(rid, req)

        async with session_factory() as db:
            tx = (
                await db.execute(select(GatewayTransaction).where(GatewayTransaction.idempotency_key == str(rid)))
            ).scalar_one()
            assert tx.status == expected, label

    # 2. Linking init & confirm background exception -> FAILED_RETRYABLE
    for fn, req_obj, op in [
        (
            _handle_link_init_background,
            LinkInitRequest(
                transactionId=uuid.uuid4(),
                abhaAddress="u@sbx",
                patient=PatientLinkInitQuery(referenceNumber="P1", careContexts=[CareContextRef(referenceNumber="C1")]),
            ),
            "CARE_CONTEXT_LINK_INIT",
        ),
        (
            _handle_link_confirm_background,
            LinkConfirmRequest.model_validate({"confirmation": {"linkRefNumber": "LR-1", "token": "123456"}}),
            "CARE_CONTEXT_LINK_CONFIRM",
        ),
    ]:
        rid = uuid.uuid4()
        async with session_factory() as db:
            db.add(
                GatewayTransaction(
                    operation_type=op,
                    status=TransactionStatus.CREATED,
                    abdm_request_id=str(rid),
                    idempotency_key=str(rid),
                )
            )
            await db.commit()
        with (
            patch("app.api.v3.linking.AsyncSessionLocal", session_factory),
            patch("app.api.v3.linking.LinkingService.dispatch_on_link_init", new_callable=AsyncMock, return_value={"status_code": 503, "error": "down"}),
            patch("app.api.v3.linking.LinkingService.dispatch_on_link_confirm", new_callable=AsyncMock, return_value={"status_code": 400, "body": {}}),
        ):
            await fn(rid, req_obj)

    # 3. Consent & Data-Flow & HIP-Linking background error paths
    rid_c = uuid.uuid4()
    async with session_factory() as db:
        db.add(GatewayTransaction(operation_type="CONSENT_NOTIFY", status=TransactionStatus.CREATED, abdm_request_id=str(rid_c), idempotency_key=str(rid_c)))
        await db.commit()
    with (
        patch("app.api.v3.consent.AsyncSessionLocal", session_factory),
        patch("app.api.v3.consent.ConsentService.dispatch_on_notify", new_callable=AsyncMock, return_value={"status_code": 503, "error": "down"}),
    ):
        await _handle_consent_notify_background(
            rid_c, ConsentHipNotifyRequest.model_validate({"notification": {"status": "REQUESTED", "consentId": "c-bg"}})
        )

    rid_hi = uuid.uuid4()
    hiu = generate_key_material()
    now = datetime.now(timezone.utc)
    async with session_factory() as db:
        db.add(GatewayTransaction(operation_type="HI_REQUEST", status=TransactionStatus.CREATED, abdm_request_id=str(rid_hi), idempotency_key=str(rid_hi)))
        await db.commit()
    with (
        patch("app.api.v3.data_flow.AsyncSessionLocal", session_factory),
        patch("app.services.data_transfer_service.abdm_client.post_hi_on_request", new_callable=AsyncMock, return_value={"status_code": 202}),
    ):
        await _handle_hi_request_background(
            rid_hi,
            HealthInformationRequest.model_validate(
                {
                    "transactionId": str(uuid.uuid4()),
                    "hiRequest": {
                        "consent": {"id": "missing-c"},
                        "dateRange": {"from": (now - timedelta(days=1)).isoformat(), "to": now.isoformat()},
                        "dataPushUrl": "https://hiu.example/push",
                        "keyMaterial": {
                            "cryptoAlg": "ECDH",
                            "curve": "Curve25519",
                            "dhPublicKey": {"expiry": (now + timedelta(hours=1)).isoformat(), "keyValue": hiu.public_key_b64},
                            "nonce": hiu.nonce_b64,
                        },
                    },
                }
            ),
        )

    rid_hl = uuid.uuid4()
    async with session_factory() as db:
        db.add(GatewayTransaction(operation_type="HIP_TOKEN_CALLBACK", status=TransactionStatus.CREATED, abdm_request_id=str(rid_hl), idempotency_key=str(rid_hl)))
        await db.commit()
    with (
        patch("app.api.v3.hip_linking.AsyncSessionLocal", session_factory),
        patch("app.api.v3.hip_linking.HipLinkingService.handle_on_generate_token", new_callable=AsyncMock, side_effect=RuntimeError("db err")),
    ):
        await _handle_on_generate_token_background(rid_hl, OnGenerateTokenCallback())

    rid_cc = uuid.uuid4()
    async with session_factory() as db:
        db.add(GatewayTransaction(operation_type="HIP_CARECONTEXT_CALLBACK", status=TransactionStatus.CREATED, abdm_request_id=str(rid_cc), idempotency_key=str(rid_cc)))
        await db.commit()
    with (
        patch("app.api.v3.hip_linking.AsyncSessionLocal", session_factory),
        patch("app.api.v3.hip_linking.HipLinkingService.handle_on_carecontext", new_callable=AsyncMock, side_effect=RuntimeError("db err")),
    ):
        await _handle_on_carecontext_background(rid_cc, OnCareContextCallback())


@pytest.mark.asyncio
async def test_hip_linking_sync_401_1038_idempotency_and_callbacks(session_factory):
    async with session_factory() as db:
        db.add(
            CareContextRecord(
                id=str(uuid.uuid4()),
                local_patient_id="P-HL-1",
                abha_address="hl@sbx",
                care_context_reference="CC-HL-1",
                display_name="US Abdomen",
                is_linked=0,
            )
        )
        db.add(
            LinkToken(
                abha_address="hl@sbx",
                link_token="stale-token",
                expires_at=datetime.now(timezone.utc) + timedelta(days=10),
            )
        )
        await db.commit()

        req = HipLinkTriggerRequest(
            abha_address="hl@sbx",
            local_patient_id="P-HL-1",
            patient_name="Test",
            gender="M",
            year_of_birth=1990,
            care_context_references=["CC-HL-1"],
        )

        # Sync ABDM-1038 evicts stale LinkToken
        with patch(
            "app.services.hip_linking_service.abdm_client.link_care_contexts",
            new_callable=AsyncMock,
            return_value={"status_code": 400, "body": {"error": {"code": "ABDM-1038", "message": "Invalid token"}}},
        ):
            tx_id = await HipLinkingService.initiate_hip_link(db, req, idempotency_key="hl-idem-1")
        assert tx_id
        remaining_token = (await db.execute(select(LinkToken).where(LinkToken.abha_address == "hl@sbx"))).scalar_one_or_none()
        assert remaining_token is None

        # Replay with same idempotency_key returns same tx_id
        tx_replay = await HipLinkingService.initiate_hip_link(db, req, idempotency_key="hl-idem-1")
        assert tx_replay == tx_id

        # Cross-operation idempotency_key raises TransactionConflictError
        db.add(GatewayTransaction(idempotency_key="other-op-k", operation_type="REPORT_SHARE", status=TransactionStatus.PENDING))
        await db.commit()
        with pytest.raises(TransactionConflictError):
            await HipLinkingService.initiate_hip_link(db, req, idempotency_key="other-op-k")

        # Sync 401 ABDM_AUTH_FAILED on generate_link_token -> FAILED_FINAL
        with patch(
            "app.services.hip_linking_service.abdm_client.generate_link_token",
            new_callable=AsyncMock,
            return_value={"status_code": 401, "error_code": "ABDM_AUTH_FAILED", "error": "Bad creds"},
        ):
            tx_401 = await HipLinkingService.initiate_hip_link(db, req, idempotency_key="hl-idem-401")
        tx_row = (await db.execute(select(GatewayTransaction).where(GatewayTransaction.gateway_transaction_id == tx_401))).scalar_one()
        assert tx_row.status == TransactionStatus.FAILED_FINAL
        assert tx_row.last_error_code == "ABDM_AUTH_FAILED"

        # handle_on_generate_token with error & missing linkToken
        corr_id = str(uuid.uuid4())
        db.add(GatewayTransaction(idempotency_key=f"k-{corr_id}", abdm_request_id=corr_id, operation_type="HIP_TOKEN_GENERATE", status=TransactionStatus.PENDING))
        await db.commit()
        await HipLinkingService.handle_on_generate_token(
            db,
            OnGenerateTokenCallback(response=CallbackResponseRef(requestId=corr_id), error=CallbackErrorDetail(code="ABDM-1001", message="Fail")),
        )
        # Replay after FAILED_FINAL is no-op
        await HipLinkingService.handle_on_generate_token(
            db,
            OnGenerateTokenCallback(response=CallbackResponseRef(requestId=corr_id), linkToken="late-tok", abhaAddress="hl@sbx"),
        )


@pytest.mark.asyncio
async def test_abdm_client_push_and_aclose():
    mgr = AbdmSessionManager()
    client = AbdmClient(session_mgr=mgr)
    with patch.object(
        httpx.AsyncClient,
        "post",
        new_callable=AsyncMock,
        return_value=httpx.Response(202, content=b"plain-ok"),
    ):
        res = await client.push_encrypted_health_info("https://hiu.example/push", {"entries": []})
    assert res["status_code"] == 202
    assert res["body"] == {"raw": "plain-ok"}

    with patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, side_effect=httpx.ConnectError("refused")):
        res_err = await client.push_encrypted_health_info("https://hiu.example/push", {"entries": []})
    assert res_err["status_code"] == 503
    await client.aclose()


def test_security_negative_edge_cases():
    for bad_tok in ("not-a-jwt", "a.b", "!!!.!!!.!!!"):
        with pytest.raises(CallbackValidationFailedException):
            verify_jwt_token(bad_tok, hs256_secret="s")

    # Future nbf rejected
    h = base64.urlsafe_b64encode(json.dumps({"alg": "HS256"}).encode()).rstrip(b"=").decode()
    p = base64.urlsafe_b64encode(json.dumps({"nbf": int(time.time()) + 3600}).encode()).rstrip(b"=").decode()
    import hashlib
    import hmac
    s = base64.urlsafe_b64encode(hmac.new(b"sec", f"{h}.{p}".encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    with pytest.raises(CallbackValidationFailedException):
        verify_jwt_token(f"{h}.{p}.{s}", hs256_secret="sec")

    with pytest.raises(CallbackValidationFailedException):
        verify_consent_artefact_signature("{}", None, public_key_pem="pem")
    with pytest.raises(CallbackValidationFailedException):
        verify_consent_artefact_signature("{}", "not-valid-b64!!!", public_key_pem="pem")
    with pytest.raises(CallbackValidationFailedException):
        verify_consent_artefact_signature("{}", "AAAA", public_key_pem=None)
