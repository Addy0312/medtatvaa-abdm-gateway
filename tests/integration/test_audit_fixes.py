"""Regression tests covering all security, data-flow, idempotency, FHIR, and reliability audit fixes."""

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
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.abdm.circuit_breaker import CircuitBreaker
from app.abdm.client import AbdmClient
from app.core.config import Settings, settings
from app.core.database import AsyncSessionLocal, Base, engine
from app.core.exceptions import AbdmUnavailableException, AbhaInvalidException, CallbackValidationFailedException
from app.core.logging_config import RedactingFormatter, redact_phi_and_secrets
from app.core.security import validate_outbound_push_url, verify_jwt_token
from app.main import app
from app.models.entities import (
    ConsentArtefactRecord,
    DiagnosticReportStore,
    GatewayTransaction,
    PatientRecord,
    TransactionStatus,
)
from app.schemas.abdm.data_flow import (
    DHPublicKey,
    HIConsentReference,
    HIDateRange,
    HIRequestBody,
    HealthInformationRequest,
    KeyMaterial,
)
from app.services.abha_service import AbhaService
from app.services.data_transfer_service import DataTransferService
from app.services.fhir_builders import FhirBuilderConfig
from app.services.fhir_bundle_assembler import FhirBundleConfig, build_diagnostic_report_bundle
from app.services.fhir_validator import validate_document_bundle
from app.services.fidelius_crypto import FideliusEncryptionError, derive_aes_key_and_iv
from app.services.fidelius_curve import generate_key_material
from app.services.retry_service import DeadLetterConflictError, DeadLetterService, is_retryable_abdm_result
from tests.unit.test_fhir_builders import _sample_payload as _fhir_sample_payload


@pytest_asyncio.fixture
async def audit_client():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


def _make_hs256(claims: dict, secret: str) -> str:
    def _b64(obj: dict) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    h = _b64({"alg": "HS256", "typ": "JWT"})
    p = _b64(claims)
    sig = hmac.new(secret.encode("utf-8"), f"{h}.{p}".encode("ascii"), hashlib.sha256).digest()
    s = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{h}.{p}.{s}"


def test_jwt_requires_exp_rejects_nan_and_prevents_alg_confusion():
    secret = "audit-secret"
    # Missing exp -> rejected
    tok_no_exp = _make_hs256({"sub": "abdm"}, secret)
    with pytest.raises(CallbackValidationFailedException, match="exp"):
        verify_jwt_token(tok_no_exp, hs256_secret=secret)

    # NaN exp -> rejected
    h = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode("ascii")
    p = base64.urlsafe_b64encode(b'{"sub":"abdm","exp":NaN}').rstrip(b"=").decode("ascii")
    sig = base64.urlsafe_b64encode(
        hmac.new(secret.encode("utf-8"), f"{h}.{p}".encode("ascii"), hashlib.sha256).digest()
    ).rstrip(b"=").decode("ascii")
    with pytest.raises(CallbackValidationFailedException):
        verify_jwt_token(f"{h}.{p}.{sig}", hs256_secret=secret)

    # Algorithm confusion: when RSA key is configured, HS256 token is rejected by default
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("utf-8")
    valid_hs = _make_hs256({"sub": "abdm", "exp": int(time.time()) + 300}, secret)
    with pytest.raises(CallbackValidationFailedException, match="disallowed"):
        verify_jwt_token(valid_hs, public_key_pem=pub_pem, hs256_secret=secret)


def test_ssrf_push_url_validation():
    # Cloud metadata always blocked even in local/test
    with pytest.raises(ValueError, match="metadata"):
        validate_outbound_push_url("http://169.254.169.254/latest/meta-data/")

    # In production, plain http and private/loopback IPs are blocked
    with patch.object(settings, "ENV", "production"):
        with pytest.raises(ValueError, match="https"):
            validate_outbound_push_url("http://hiu.example.com/push")
        with pytest.raises(ValueError, match="forbidden"):
            validate_outbound_push_url("https://127.0.0.1/push")
        with pytest.raises(ValueError, match="forbidden"):
            validate_outbound_push_url("https://10.0.0.5/push")


def test_production_security_fail_closed():
    prod = Settings(ENV="production", INTERNAL_API_KEY=None, ABDM_VERIFY_WEBHOOK_JWT=False)
    with pytest.raises(RuntimeError, match="INTERNAL_API_KEY"):
        prod.validate_production_security()

    # Consent signature verification must also be enabled with a public key in production
    prod_no_consent = Settings(
        ENV="production",
        INTERNAL_API_KEY="strong-key",
        ABDM_VERIFY_WEBHOOK_JWT=True,
        ABDM_JWT_JWKS_URL="https://dev.abdm.gov.in/gateway/v0.5/certs",
        ABDM_VERIFY_CONSENT_SIGNATURE=False,
        OTP_HMAC_SECRET="prod-otp-secret",
    )
    with pytest.raises(RuntimeError, match="ABDM_VERIFY_CONSENT_SIGNATURE"):
        prod_no_consent.validate_production_security()

    prod_no_consent_key = Settings(
        ENV="production",
        INTERNAL_API_KEY="strong-key",
        ABDM_VERIFY_WEBHOOK_JWT=True,
        ABDM_JWT_JWKS_URL="https://dev.abdm.gov.in/gateway/v0.5/certs",
        ABDM_VERIFY_CONSENT_SIGNATURE=True,
        ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM=None,
        OTP_HMAC_SECRET="prod-otp-secret",
    )
    with pytest.raises(RuntimeError, match="ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM"):
        prod_no_consent_key.validate_production_security()


def test_jwt_rs512_verification_supported():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    def _b64url(obj: dict) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    header = _b64url({"alg": "RS512", "typ": "JWT"})
    payload = _b64url({"sub": "abdm-gateway", "exp": int(time.time()) + 300})
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = priv.sign(signing_input, padding.PKCS1v15(), hashes.SHA512())
    token = f"{header}.{payload}.{base64.urlsafe_b64encode(sig).rstrip(b'=').decode('ascii')}"
    claims = verify_jwt_token(token, public_key_pem=pub_pem)
    assert claims["sub"] == "abdm-gateway"


def test_circuit_breaker_single_probe_and_hiu_isolation():
    cb = CircuitBreaker(failure_threshold=1, recovery_seconds=0.01)
    assert cb.allow_request() is True
    cb.record_failure()
    assert cb._state == CircuitBreaker.OPEN
    time.sleep(0.02)
    # Pure state read does not mutate _state
    assert cb.state == CircuitBreaker.HALF_OPEN
    assert cb._state == CircuitBreaker.OPEN
    # Only one probe allowed in HALF_OPEN
    assert cb.allow_request() is True
    assert cb.allow_request() is False
    cb.record_success()
    assert cb.state == CircuitBreaker.CLOSED

    # CIRCUIT_OPEN is not retryable
    assert is_retryable_abdm_result({"status_code": 503, "error_code": "CIRCUIT_OPEN"}) is False


@pytest.mark.asyncio
async def test_hiu_push_failure_does_not_trip_central_breaker():
    c = AbdmClient()
    c.circuit_breaker = CircuitBreaker(failure_threshold=1, recovery_seconds=30.0)
    res = await c.push_encrypted_health_info("http://169.254.169.254/meta", {"a": 1})
    assert res["status_code"] == 400
    assert c.circuit_breaker.state == CircuitBreaker.CLOSED


@pytest.mark.asyncio
async def test_empty_care_contexts_no_leak_and_hi_types_enforced():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        suffix = uuid.uuid4().hex[:8]
        abha = f"leak_{suffix}@sbx"
        tx = GatewayTransaction(
            gateway_transaction_id=f"gw_{suffix}",
            idempotency_key=f"ik_{suffix}",
            operation_type="REPORT_SHARE",
            status=TransactionStatus.PENDING,
        )
        db.add(tx)
        await db.flush()
        payload = _fhir_sample_payload(
            patient={"local_patient_id": f"P-{suffix}", "abha_address": abha},
            study={"local_study_id": f"CC-{suffix}"},
            report={"local_report_id": f"RPT-{suffix}"},
        )
        db.add(
            DiagnosticReportStore(
                id=str(uuid.uuid4()),
                abha_address=abha,
                local_patient_id=f"P-{suffix}",
                care_context_reference=f"CC-{suffix}",
                local_report_id=f"RPT-{suffix}",
                idempotency_key=f"ik_{suffix}",
                gateway_transaction_id=tx.gateway_transaction_id,
                payload_json=payload.model_dump_json(),
                payload_hash="0" * 64,
            )
        )
        # 1. Consent with empty care_contexts must NOT leak any reports
        empty_consent = ConsentArtefactRecord(
            id=str(uuid.uuid4()),
            consent_id=f"c-empty-{suffix}",
            status="GRANTED",
            abha_address=abha,
            care_contexts="[]",
            hi_types='["DiagnosticReport"]',
            date_range_from=datetime(2020, 1, 1, tzinfo=timezone.utc),
            date_range_to=datetime(2030, 1, 1, tzinfo=timezone.utc),
            data_erase_at=datetime.now(timezone.utc) + timedelta(days=1),
        )
        # 2. Consent with hiTypes=["Prescription"] must be rejected
        rx_consent = ConsentArtefactRecord(
            id=str(uuid.uuid4()),
            consent_id=f"c-rx-{suffix}",
            status="GRANTED",
            abha_address=abha,
            care_contexts=json.dumps([{"patientReference": f"P-{suffix}", "careContextReference": f"CC-{suffix}"}]),
            hi_types='["Prescription"]',
            date_range_from=datetime(2020, 1, 1, tzinfo=timezone.utc),
            date_range_to=datetime(2030, 1, 1, tzinfo=timezone.utc),
            data_erase_at=datetime.now(timezone.utc) + timedelta(days=1),
        )
        db.add_all([empty_consent, rx_consent])
        await db.commit()

        hiu_km = generate_key_material()
        req = HealthInformationRequest(
            transactionId=uuid.uuid4(),
            hiRequest=HIRequestBody(
                consent=HIConsentReference(id=empty_consent.consent_id),
                dateRange=HIDateRange(
                    **{
                        "from": datetime(2020, 1, 1, tzinfo=timezone.utc),
                        "to": datetime(2030, 1, 1, tzinfo=timezone.utc),
                    }
                ),
                dataPushUrl="https://hiu.example.com/push",
                keyMaterial=KeyMaterial(
                    cryptoAlg="ECDH",
                    curve="Curve25519",
                    dhPublicKey=DHPublicKey(
                        expiry=datetime.now(timezone.utc) + timedelta(hours=1),
                        parameters="Curve25519/32byte random key",
                        keyValue=hiu_km.public_key_b64,
                    ),
                    nonce=hiu_km.nonce_b64,
                ),
            ),
        )
        push_payload, status_items = await DataTransferService.assemble_and_encrypt_entries(db, req, empty_consent)
        assert push_payload.entries == []
        assert status_items == []

        rx_req = req.model_copy(
            update={"hiRequest": req.hiRequest.model_copy(update={"consent": HIConsentReference(id=rx_consent.consent_id)})}
        )
        ack, consent_out, _ = await DataTransferService.validate_and_ack_request(db, uuid.uuid4(), rx_req)
        assert consent_out is None
        assert ack.error is not None
        assert "DiagnosticReport" in ack.error.message


@pytest.mark.asyncio
async def test_patients_persistence_and_care_context_idempotency_conflict(audit_client: AsyncClient):
    suffix = uuid.uuid4().hex[:8]
    idem_pat = f"pat-idem-{suffix}"
    res = await audit_client.post(
        "/api/v1/patients",
        headers={"x-idempotency-key": idem_pat},
        json={
            "local_patient_id": f"P-PERSIST-{suffix}",
            "abha_address": f"persist_{suffix}@sbx",
            "name": "Persisted Patient",
            "gender": "F",
            "year_of_birth": 1990,
        },
    )
    assert res.status_code == 201
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(PatientRecord).where(PatientRecord.local_patient_id == f"P-PERSIST-{suffix}"))
        ).scalar_one_or_none()
        assert row is not None
        assert row.name == "Persisted Patient"
        tx = (
            await db.execute(select(GatewayTransaction).where(GatewayTransaction.idempotency_key == idem_pat))
        ).scalar_one()
        assert tx.abdm_transaction_id is None
        assert tx.request_hash is not None

    # Care context idempotency conflict on mutated body
    idem_cc = f"cc-idem-{suffix}"
    r1 = await audit_client.post(
        "/api/v1/care-contexts",
        headers={"x-idempotency-key": idem_cc},
        json={
            "local_patient_id": f"P-PERSIST-{suffix}",
            "abha_address": f"persist_{suffix}@sbx",
            "care_context_reference": f"CC-1-{suffix}",
            "display_name": "Scan 1",
        },
    )
    assert r1.status_code == 201
    r2 = await audit_client.post(
        "/api/v1/care-contexts",
        headers={"x-idempotency-key": idem_cc},
        json={
            "local_patient_id": f"P-PERSIST-{suffix}",
            "abha_address": f"persist_{suffix}@sbx",
            "care_context_reference": f"CC-2-{suffix}",
            "display_name": "Scan 2",
        },
    )
    assert r2.status_code == 409
    assert r2.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_CONFLICT"


@pytest.mark.asyncio
async def test_middleware_rejects_bad_content_length_and_oversized_body(audit_client: AsyncClient):
    r_bad = await audit_client.post(
        "/api/v1/health",
        headers={"content-length": "not-a-number"},
    )
    assert r_bad.status_code == 400
    assert r_bad.json()["error_code"] == "INVALID_CONTENT_LENGTH"

    with patch.object(settings, "MAX_REQUEST_BODY_BYTES", 32):
        r_big = await audit_client.post(
            "/api/v1/patients",
            headers={"x-idempotency-key": "big-1"},
            content=b"x" * 100,
        )
        assert r_big.status_code == 413
        assert r_big.json()["error_code"] == "PAYLOAD_TOO_LARGE"


@pytest.mark.asyncio
async def test_dlq_replay_rejects_already_replayed():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        ev = await DeadLetterService.record_dead_letter(
            db,
            request_id=str(uuid.uuid4()),
            method="POST",
            endpoint="/api/hiecm/consent/v3/request/hip/on-notify",
            payload={"ok": True},
            attempts=1,
            last_status_code=503,
            last_error="503",
            include_hip_id=True,
        )
        replayed = await DeadLetterService.replay_event(
            db,
            ev.id,
            AsyncMock(return_value={"status_code": 202, "body": {}}),
        )
        assert replayed is not None
        assert replayed.status == "REPLAYED"
        with pytest.raises(DeadLetterConflictError):
            await DeadLetterService.replay_event(
                db,
                ev.id,
                AsyncMock(return_value={"status_code": 202, "body": {}}),
            )


def test_fhir_validator_blocks_xss_and_missing_section_ref():
    payload = _fhir_sample_payload()
    bundle = build_diagnostic_report_bundle(
        payload=payload,
        builder_config=FhirBuilderConfig(
            facility_identifier_system="https://facility.abdm.gov.in",
            patient_identifier_system="https://medtatvaa.in/patient",
            practitioner_identifier_system="https://hpr.abdm.gov.in",
            abha_identifier_system="https://abha.abdm.gov.in/address",
        ),
        bundle_config=FhirBundleConfig(
            bundle_identifier_system="https://medtatvaa.in/bundle",
            report_identifier_system="https://medtatvaa.in/report",
        ),
        pdf_bytes=b"%PDF-1.4\n%%EOF\n",
        bundle_timestamp=datetime(2026, 10, 31, 10, 30, 0, tzinfo=timezone.utc),
    )
    # Inject XSS script tag into Patient narrative
    bundle["entry"][1]["resource"]["text"]["div"] = (
        '<div xmlns="http://www.w3.org/1999/xhtml"><script>alert(1)</script></div>'
    )
    # Remove Composition.section[0].entry[0].reference
    del bundle["entry"][0]["resource"]["section"][0]["entry"][0]["reference"]
    # Corrupt Bundle.meta.lastUpdated
    bundle["meta"]["lastUpdated"] = "not-a-timestamp"

    report = validate_document_bundle(bundle)
    codes = {i.code for i in report.blocking_issues}
    assert "NARRATIVE_FORBIDDEN_TAG" in codes
    assert "REFERENCE_MISSING" in codes
    assert "BUNDLE_META_LAST_UPDATED_INVALID" in codes


def test_logging_redacts_jwt_headers_aadhaar_mobile_and_tracebacks():
    sample = "x-api-key: secret123 mobile=9876543210 aadhaar=2345 6789 0123 jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.abcdefghijk"
    masked = redact_phi_and_secrets(sample)
    assert "secret123" not in masked
    assert "9876543210" not in masked
    assert "2345 6789 0123" not in masked
    assert "[REDACTED_JWT]" in masked

    fmt = RedactingFormatter("%(message)s")
    try:
        raise RuntimeError("boom x-api-key=topsecret999")
    except RuntimeError:
        rec = logging.LogRecord("test", logging.ERROR, __file__, 1, "failed", (), __import__("sys").exc_info())
    rendered = fmt.format(rec)
    assert "topsecret999" not in rendered


def test_fidelius_rejects_identical_nonces():
    n = b"\x11" * 32
    with pytest.raises(FideliusEncryptionError, match="identical"):
        derive_aes_key_and_iv(b"\x22" * 32, n, n)


@pytest.mark.asyncio
async def test_abha_service_production_gate_and_otp_lockout():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        with patch.object(settings, "ENV", "production"), patch.object(settings, "ABHA_USE_LIVE_SANDBOX", False):
            with pytest.raises(AbdmUnavailableException):
                await AbhaService.initiate_verification(db, "user@sbx", "MOBILE_OTP", f"abha-prod-{uuid.uuid4().hex[:6]}")

        res = await AbhaService.initiate_verification(db, "lock@sbx", "MOBILE_OTP", f"abha-lock-{uuid.uuid4().hex[:6]}")
        for _ in range(3):
            with pytest.raises(AbhaInvalidException):
                await AbhaService.confirm_otp(db, res.transaction_id, "000000")
        # 4th attempt locked even with valid test OTP
        with pytest.raises(AbhaInvalidException, match="Maximum OTP"):
            await AbhaService.confirm_otp(db, res.transaction_id, "123456")


@pytest.mark.asyncio
async def test_hi_push_is_paginated_and_stops_on_failed_page():
    from types import SimpleNamespace

    from app.schemas.abdm.data_flow import DataPushEntry, DataPushPayload, HIStatusResponseItem

    hiu = generate_key_material()
    hip = generate_key_material()
    tx = uuid.uuid4()
    km = KeyMaterial(
        cryptoAlg="ECDH",
        curve="Curve25519",
        dhPublicKey=DHPublicKey(
            expiry=datetime.now(timezone.utc) + timedelta(hours=1),
            parameters="Curve25519/32byte random key",
            keyValue=hip.public_key_b64,
        ),
        nonce=hip.nonce_b64,
    )
    entries = [
        DataPushEntry(content=f"c{i}", checksum="x", careContextReference=f"CC-{i}") for i in range(5)
    ]
    payload = DataPushPayload(transactionId=tx, entries=entries, keyMaterial=km)
    status_items = [HIStatusResponseItem(careContextReference=f"CC-{i}", hiStatus="OK", description="ok") for i in range(5)]
    request = HealthInformationRequest(
        transactionId=tx,
        hiRequest=HIRequestBody(
            consent=HIConsentReference(id="c-page"),
            dateRange=HIDateRange(**{"from": datetime(2020, 1, 1, tzinfo=timezone.utc), "to": datetime(2030, 1, 1, tzinfo=timezone.utc)}),
            dataPushUrl="https://hiu.example.com/push",
            keyMaterial=km.model_copy(update={"nonce": hiu.nonce_b64}),
        ),
    )
    ack = SimpleNamespace(error=None, model_dump=lambda **_: {})
    consent = SimpleNamespace()
    ok = {"status_code": 202, "body": {}}

    async def run(push_side_effect):
        push = AsyncMock(side_effect=push_side_effect)
        with (
            patch.object(settings, "HI_PUSH_PAGE_SIZE", 2),
            patch.object(DataTransferService, "validate_and_ack_request", AsyncMock(return_value=(ack, consent, None))),
            patch.object(DataTransferService, "assemble_and_encrypt_entries", AsyncMock(return_value=(payload, status_items))),
            patch("app.services.data_transfer_service.ConsentService.get_valid_consent", AsyncMock(return_value=consent)),
            patch("app.services.data_transfer_service.abdm_client.post_hi_on_request", AsyncMock(return_value=ok)),
            patch("app.services.data_transfer_service.abdm_client.post_hi_notify", AsyncMock(return_value=ok)),
            patch("app.services.data_transfer_service.abdm_client.push_encrypted_health_info", push),
        ):
            out = await DataTransferService.process_full_hi_request(None, uuid.uuid4(), request)  # type: ignore[arg-type]
        return out, push

    out, push = await run([ok, ok, ok])
    assert push.await_count == 3
    pages = [c.kwargs["payload"] for c in push.await_args_list]
    assert [p["pageNumber"] for p in pages] == [0, 1, 2]
    assert {p["pageCount"] for p in pages} == {3}
    assert [len(p["entries"]) for p in pages] == [2, 2, 1]
    assert out["session_status"] == "TRANSFERRED"

    out_fail, push_fail = await run([ok, {"status_code": 503, "error": "down"}])
    assert push_fail.await_count == 2
    assert out_fail["session_status"] == "FAILED"
