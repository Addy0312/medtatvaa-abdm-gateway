"""Sandbox readiness & local in-process E2E synthetic verification harness (Days 33-34)."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base
from app.models.entities import CareContextRecord, GatewayTransaction
from app.schemas.abdm.consent import ConsentHipNotifyRequest
from app.schemas.abdm.data_flow import HealthInformationRequest
from app.schemas.canonical_report import CanonicalDiagnosticReportPayload
from app.services.consent_service import ConsentService
from app.services.data_transfer_service import DataTransferService
from app.services.diagnostic_report_service import DiagnosticReportService
from app.services.fhir_validator import validate_document_bundle
from app.services.fidelius_crypto import decrypt_data
from app.services.fidelius_curve import generate_key_material


async def run_local_e2e_check() -> int:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    now = datetime.now(timezone.utc)
    abha = "sandbox-check@sbx"
    study_id = "US-SBX-001"
    report_id = "RPT-SBX-001"
    consent_id = f"c-{uuid.uuid4().hex[:8]}"

    async with session_factory() as db:
        tx = GatewayTransaction(
            gateway_transaction_id=f"gw_{uuid.uuid4().hex[:16]}",
            idempotency_key=f"sbx-{uuid.uuid4().hex[:8]}",
            operation_type="REPORT_SHARE",
        )
        db.add(tx)
        db.add(
            CareContextRecord(
                id=str(uuid.uuid4()),
                local_patient_id="P-SBX-1",
                abha_address=abha,
                care_context_reference=study_id,
                display_name="Ultrasound Abdomen",
                is_linked=1,
            )
        )
        await db.flush()

        canonical = CanonicalDiagnosticReportPayload.model_validate(
            {
                "schema_version": "1.0",
                "facility": {"facility_id": settings.ABDM_HIP_ID, "name": settings.DEFAULT_FACILITY_NAME},
                "patient": {
                    "local_patient_id": "P-SBX-1",
                    "abha_address": abha,
                    "name": "Sandbox Synthetic Patient",
                    "gender": "F",
                    "year_of_birth": 1990,
                },
                "study": {
                    "local_study_id": study_id,
                    "study_instance_uid": "1.2.840.113619.2.55.3.100001",
                    "modality": "US",
                    "study_date_time": (now - timedelta(hours=1)).isoformat(),
                    "description": "Ultrasound Abdomen",
                },
                "report": {
                    "local_report_id": report_id,
                    "status": "FINAL",
                    "title": "US Abdomen Report",
                    "findings": "Normal synthetic findings.",
                    "impression": "Normal synthetic impression.",
                    "finalized_at": (now - timedelta(minutes=30)).isoformat(),
                },
                "reporting_practitioner": {"name": "Dr. Sandbox", "registration_number": "NMC-0001"},
            }
        )
        await DiagnosticReportService.persist_canonical_report(
            db, canonical, tx.idempotency_key, tx, commit=True
        )

        await ConsentService.process_consent_notify(
            db,
            uuid.uuid4(),
            ConsentHipNotifyRequest.model_validate(
                {
                    "notification": {
                        "status": "GRANTED",
                        "consentId": consent_id,
                        "consentDetail": {
                            "consentId": consent_id,
                            "createdAt": now.isoformat(),
                            "patient": {"id": abha},
                            "careContexts": [{"patientReference": "P-SBX-1", "careContextReference": study_id}],
                            "hiTypes": ["DiagnosticReport"],
                            "permission": {
                                "dateRange": {"from": (now - timedelta(days=1)).isoformat(), "to": now.isoformat()},
                                "dataEraseAt": (now + timedelta(days=10)).isoformat(),
                            },
                        },
                    }
                }
            ),
        )

        hiu = generate_key_material()
        hi_req = HealthInformationRequest.model_validate(
            {
                "transactionId": str(uuid.uuid4()),
                "hiRequest": {
                    "consent": {"id": consent_id},
                    "dateRange": {"from": (now - timedelta(days=1)).isoformat(), "to": now.isoformat()},
                    "dataPushUrl": "https://hiu.sandbox.example/push",
                    "keyMaterial": {
                        "cryptoAlg": "ECDH",
                        "curve": "Curve25519",
                        "dhPublicKey": {
                            "expiry": (now + timedelta(hours=1)).isoformat(),
                            "keyValue": hiu.public_key_b64,
                        },
                        "nonce": hiu.nonce_b64,
                    },
                },
            }
        )

        captured_push: dict = {}

        async def _capture_push(data_push_url: str, payload: dict, request_id=None):
            captured_push["payload"] = payload
            return {"status_code": 202, "body": {}}

        with (
            patch("app.services.data_transfer_service.abdm_client.post_hi_on_request", new_callable=AsyncMock, return_value={"status_code": 202}),
            patch("app.services.data_transfer_service.abdm_client.push_encrypted_health_info", side_effect=_capture_push),
            patch("app.services.data_transfer_service.abdm_client.post_hi_notify", new_callable=AsyncMock, return_value={"status_code": 202}),
        ):
            outcome = await DataTransferService.process_full_hi_request(db, uuid.uuid4(), hi_req)

        if outcome.get("session_status") != "TRANSFERRED" or outcome.get("entries_pushed") != 1:
            print(f"FAIL: E2E transfer did not succeed: {outcome}")
            return 1

        pushed = captured_push["payload"]
        decrypted = decrypt_data(
            pushed["entries"][0]["content"],
            hiu.private_key_b64,
            hiu.nonce_b64,
            pushed["keyMaterial"]["dhPublicKey"]["keyValue"],
            pushed["keyMaterial"]["nonce"],
        )
        validation = validate_document_bundle(json.loads(decrypted))
        if not validation.is_valid:
            print(f"FAIL: Decrypted FHIR bundle invalid: {validation.blocking_issues}")
            return 1

    await engine.dispose()
    print("PASS: sandbox_e2e_check (consent=OK, fhir=VALID, fidelius_encrypt_decrypt=OK, notify=TRANSFERRED)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_local_e2e_check()))
