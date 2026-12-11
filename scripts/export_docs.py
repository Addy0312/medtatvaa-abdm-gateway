import json
import os
import sys

# Ensure project root is in Python path
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from app.main import app


def _api_key_header() -> dict[str, str]:
    return {"key": "X-API-Key", "value": "{{api_key}}", "type": "text"}


def _json_headers(idem_key: str | None = None) -> list[dict[str, str]]:
    headers = [_api_key_header(), {"key": "Content-Type", "value": "application/json", "type": "text"}]
    if idem_key:
        headers.append({"key": "x-idempotency-key", "value": idem_key, "type": "text"})
    return headers


def export_documentation() -> None:
    docs_dir = os.path.join(REPO_ROOT, "docs")
    os.makedirs(docs_dir, exist_ok=True)

    # 1. Export OpenAPI JSON
    openapi_data = app.openapi()
    openapi_path = os.path.join(docs_dir, "openapi.json")
    with open(openapi_path, "w", encoding="utf-8") as f:
        json.dump(openapi_data, f, indent=2)
    print(f"Exported OpenAPI specification to: {openapi_path}")

    # 2. Build Postman Collection v2.1.0
    postman_collection = {
        "info": {
            "name": "Medtatvaa ABDM Gateway API",
            "description": "Standalone REST API contract for MistiqRad and iMagic Neo integration (v1.0.0)",
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "item": [
            {
                "name": "System Health Check",
                "request": {
                    "method": "GET",
                    "header": [],
                    "url": {"raw": "{{base_url}}/api/v1/health", "host": ["{{base_url}}"], "path": ["api", "v1", "health"]},
                },
            },
            {
                "name": "Liveness Probe",
                "request": {
                    "method": "GET",
                    "header": [],
                    "url": {
                        "raw": "{{base_url}}/api/v1/health/live",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "health", "live"],
                    },
                },
            },
            {
                "name": "Readiness Probe",
                "request": {
                    "method": "GET",
                    "header": [],
                    "url": {
                        "raw": "{{base_url}}/api/v1/health/ready",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "health", "ready"],
                    },
                },
            },
            {
                "name": "M1 - Initiate ABHA Verification",
                "request": {
                    "method": "POST",
                    "header": _json_headers("req-abha-001"),
                    "body": {
                        "mode": "raw",
                        "raw": json.dumps({"abha_address": "sandbox-user@sbx", "auth_mode": "MOBILE_OTP"}, indent=2),
                    },
                    "url": {
                        "raw": "{{base_url}}/api/v1/abha/verify-or-link",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "abha", "verify-or-link"],
                    },
                },
            },
            {
                "name": "M1 - Confirm ABHA OTP",
                "request": {
                    "method": "POST",
                    "header": _json_headers(),
                    "body": {
                        "mode": "raw",
                        "raw": json.dumps({"transaction_id": "{{transaction_id}}", "otp": "123456"}, indent=2),
                    },
                    "url": {
                        "raw": "{{base_url}}/api/v1/abha/confirm-otp",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "abha", "confirm-otp"],
                    },
                },
            },
            {
                "name": "Register Patient",
                "request": {
                    "method": "POST",
                    "header": _json_headers("req-patient-001"),
                    "body": {
                        "mode": "raw",
                        "raw": json.dumps(
                            {
                                "local_patient_id": "P12345",
                                "abha_address": "sandbox-user@sbx",
                                "name": "Test Patient",
                                "gender": "F",
                                "year_of_birth": 1980,
                            },
                            indent=2,
                        ),
                    },
                    "url": {"raw": "{{base_url}}/api/v1/patients", "host": ["{{base_url}}"], "path": ["api", "v1", "patients"]},
                },
            },
            {
                "name": "List Patients",
                "request": {
                    "method": "GET",
                    "header": [_api_key_header()],
                    "url": {"raw": "{{base_url}}/api/v1/patients", "host": ["{{base_url}}"], "path": ["api", "v1", "patients"]},
                },
            },
            {
                "name": "Create Care Context",
                "request": {
                    "method": "POST",
                    "header": _json_headers("req-cc-001"),
                    "body": {
                        "mode": "raw",
                        "raw": json.dumps(
                            {
                                "local_patient_id": "P12345",
                                "abha_address": "sandbox-user@sbx",
                                "care_context_reference": "US-2026-0001",
                                "display_name": "Ultrasound Abdomen - 31 Oct 2026",
                            },
                            indent=2,
                        ),
                    },
                    "url": {
                        "raw": "{{base_url}}/api/v1/care-contexts",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "care-contexts"],
                    },
                },
            },
            {
                "name": "List Care Contexts",
                "request": {
                    "method": "GET",
                    "header": [_api_key_header()],
                    "url": {
                        "raw": "{{base_url}}/api/v1/care-contexts",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "care-contexts"],
                    },
                },
            },
            {
                "name": "M2 - HIP-Initiated Care Context Link",
                "request": {
                    "method": "POST",
                    "header": _json_headers("req-hiplink-001"),
                    "body": {
                        "mode": "raw",
                        "raw": json.dumps(
                            {
                                "abha_address": "sandbox-user@sbx",
                                "local_patient_id": "P12345",
                                "patient_name": "Test Patient",
                                "gender": "F",
                                "year_of_birth": 1980,
                                "care_context_references": ["US-2026-0001"],
                            },
                            indent=2,
                        ),
                    },
                    "url": {
                        "raw": "{{base_url}}/api/v1/care-contexts/hip-link",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "care-contexts", "hip-link"],
                    },
                },
            },
            {
                "name": "Submit Canonical Diagnostic Report",
                "request": {
                    "method": "POST",
                    "header": _json_headers("req-report-001"),
                    "body": {
                        "mode": "raw",
                        "raw": json.dumps(
                            {
                                "schema_version": "1.0",
                                "facility": {"facility_id": "SBX-FACILITY-001", "name": "Demo Imaging Centre"},
                                "patient": {
                                    "local_patient_id": "P12345",
                                    "abha_address": "sandbox-user@sbx",
                                    "name": "Test Patient",
                                    "gender": "F",
                                    "year_of_birth": 1980,
                                },
                                "study": {
                                    "local_study_id": "US-2026-0001",
                                    "study_instance_uid": "1.2.840.113619.2.55.3.12345",
                                    "modality": "US",
                                    "study_date_time": "2026-10-31T10:00:00+05:30",
                                    "description": "Ultrasound Abdomen",
                                },
                                "report": {
                                    "local_report_id": "RPT-0001",
                                    "status": "FINAL",
                                    "title": "US Abdomen",
                                    "findings": "Normal ultrasound whole abdomen study.",
                                    "impression": "No focal abnormality detected.",
                                    "finalized_at": "2026-10-31T10:20:00+05:30",
                                },
                                "reporting_practitioner": {
                                    "name": "Dr. Test Radiologist",
                                    "registration_number": "TEST-REG-1234",
                                },
                            },
                            indent=2,
                        ),
                    },
                    "url": {
                        "raw": "{{base_url}}/api/v1/records/diagnostic-report",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "records", "diagnostic-report"],
                    },
                },
            },
            {
                "name": "List Diagnostic Reports (Metadata)",
                "request": {
                    "method": "GET",
                    "header": [_api_key_header()],
                    "url": {
                        "raw": "{{base_url}}/api/v1/records/diagnostic-reports",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "records", "diagnostic-reports"],
                    },
                },
            },
            {
                "name": "Get Transaction Status",
                "request": {
                    "method": "GET",
                    "header": [_api_key_header()],
                    "url": {
                        "raw": "{{base_url}}/api/v1/transactions/{{transaction_id}}",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "transactions", "{{transaction_id}}"],
                    },
                },
            },
            {
                "name": "List Dead-Letter Queue Events",
                "request": {
                    "method": "GET",
                    "header": [_api_key_header()],
                    "url": {"raw": "{{base_url}}/api/v1/dlq", "host": ["{{base_url}}"], "path": ["api", "v1", "dlq"]},
                },
            },
            {
                "name": "Replay DLQ Event",
                "request": {
                    "method": "POST",
                    "header": [_api_key_header()],
                    "url": {
                        "raw": "{{base_url}}/api/v1/dlq/{{dlq_event_id}}/replay",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "dlq", "{{dlq_event_id}}", "replay"],
                    },
                },
            },
            {
                "name": "Discard DLQ Event",
                "request": {
                    "method": "POST",
                    "header": [_api_key_header()],
                    "url": {
                        "raw": "{{base_url}}/api/v1/dlq/{{dlq_event_id}}/discard",
                        "host": ["{{base_url}}"],
                        "path": ["api", "v1", "dlq", "{{dlq_event_id}}", "discard"],
                    },
                },
            },
        ],
        "variable": [
            {"key": "base_url", "value": "http://localhost:8000", "type": "string"},
            {"key": "api_key", "value": "", "type": "string"},
            {"key": "transaction_id", "value": "gw_example_id", "type": "string"},
            {"key": "dlq_event_id", "value": "dlq_example_id", "type": "string"},
        ],
    }

    postman_path = os.path.join(docs_dir, "Medtatvaa_Gateway_Postman_Collection.json")
    with open(postman_path, "w", encoding="utf-8") as f:
        json.dump(postman_collection, f, indent=2)
    print(f"Exported Postman collection to: {postman_path}")


if __name__ == "__main__":
    export_documentation()
