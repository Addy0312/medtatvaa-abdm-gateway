"""Mock MistiqRad RIS/PACS client exercising the internal Medtatvaa ABDM Gateway API (Day 31)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import httpx

GATEWAY_BASE_URL = "http://localhost:8000/api/v1"


def run_mistiqrad_workflow(base_url: str = GATEWAY_BASE_URL, api_key: str | None = None) -> dict:
    headers_base = {"X-API-Key": api_key} if api_key else {}
    patient_abha = f"mistiq.{uuid.uuid4().hex[:6]}@sbx"
    local_patient_id = f"MR-{uuid.uuid4().hex[:6].upper()}"
    study_id = f"MR-US-{uuid.uuid4().hex[:6].upper()}"
    report_id = f"MR-RPT-{uuid.uuid4().hex[:6].upper()}"
    now_iso = datetime.now(timezone.utc).isoformat()

    with httpx.Client(base_url=base_url, timeout=10.0, trust_env=False) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 200

        r_pat = client.post(
            "/patients",
            json={
                "local_patient_id": local_patient_id,
                "abha_address": patient_abha,
                "name": "MistiqRad Test Patient",
                "gender": "F",
                "year_of_birth": 1992,
            },
            headers={**headers_base, "x-idempotency-key": f"mr-pat-{uuid.uuid4().hex[:8]}"},
        )
        assert r_pat.status_code == 201, r_pat.text

        r_cc = client.post(
            "/care-contexts",
            json={
                "local_patient_id": local_patient_id,
                "abha_address": patient_abha,
                "care_context_reference": study_id,
                "display_name": "MistiqRad Obstetric Ultrasound",
            },
            headers={**headers_base, "x-idempotency-key": f"mr-cc-{uuid.uuid4().hex[:8]}"},
        )
        assert r_cc.status_code == 201, r_cc.text

        r_rpt = client.post(
            "/records/diagnostic-report",
            json={
                "schema_version": "1.0",
                "facility": {"facility_id": "SBX-FACILITY-001", "name": "MistiqRad Imaging"},
                "patient": {
                    "local_patient_id": local_patient_id,
                    "abha_address": patient_abha,
                    "name": "MistiqRad Test Patient",
                    "gender": "F",
                    "year_of_birth": 1992,
                },
                "study": {
                    "local_study_id": study_id,
                    "study_instance_uid": f"1.2.840.113619.2.55.4.{uuid.uuid4().int % 10**10}",
                    "modality": "US",
                    "study_date_time": now_iso,
                    "description": "MistiqRad Obstetric Ultrasound",
                },
                "report": {
                    "local_report_id": report_id,
                    "status": "FINAL",
                    "title": "Obstetric Ultrasound Report",
                    "findings": "Single live intrauterine gestation with normal cardiac activity.",
                    "impression": "Normal obstetric ultrasound.",
                    "finalized_at": now_iso,
                },
                "reporting_practitioner": {
                    "name": "Dr. Kavita Rao",
                    "registration_number": "NMC-88210",
                },
            },
            headers={**headers_base, "x-idempotency-key": f"mr-rpt-{uuid.uuid4().hex[:8]}"},
        )
        assert r_rpt.status_code == 202, r_rpt.text
        tx_id = r_rpt.json()["transaction_id"]

        r_tx = client.get(f"/transactions/{tx_id}", headers=headers_base)
        assert r_tx.status_code == 200, r_tx.text
        return {"transaction_id": tx_id, "abha_address": patient_abha, "study_id": study_id}


if __name__ == "__main__":
    result = run_mistiqrad_workflow()
    print(f"MistiqRad mock workflow OK: {result}")
