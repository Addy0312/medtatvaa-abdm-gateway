# Integration Guide — MistiqRad & iMagic Neo

## 1. Base URL & Authentication
- Base URL: `http://<gateway-host>:8000/api/v1`
- When `INTERNAL_API_KEY` is configured on the gateway, send `X-API-Key: <key>` on every `/api/v1/*` call (health probes `/api/v1/health`, `/health/live`, `/health/ready` remain unauthenticated for load balancers).
- All mutating endpoints require `x-idempotency-key` (1–128 chars). Replaying an identical body with the same key returns the original response; reusing a key with a different body or operation type returns `409 Conflict`.

## 2. Standard Clinical Workflow
1. **Verify ABHA (M1)**:
   - `POST /api/v1/abha/verify-or-link` (`abha_address`, `auth_mode`: `MOBILE_OTP` | `AADHAAR_OTP`)
   - `POST /api/v1/abha/confirm-otp` (`transaction_id`, `otp`: 6 digits)
2. **Register Patient**:
   - `POST /api/v1/patients` (`local_patient_id`, `abha_address`, `name`, `gender`, `year_of_birth`)
3. **Register Care Context**:
   - `POST /api/v1/care-contexts` (`local_patient_id`, `abha_address`, `care_context_reference`, `display_name`)
4. **Trigger HIP-Initiated Linking (optional push to ABDM)**:
   - `POST /api/v1/care-contexts/hip-link` (accepts optional `x-idempotency-key`)
5. **Submit Canonical Ultrasound Report**:
   - `POST /api/v1/records/diagnostic-report` → returns `202 Accepted` with `transaction_id`
6. **Poll Transaction Status**:
   - `GET /api/v1/transactions/{transaction_id}`

## 3. Stable Error Codes
| HTTP | `error_code` | Meaning |
|---|---|---|
| 400 | `CALLBACK_VALIDATION_FAILED` | Inbound ABDM JWT or consent signature invalid |
| 401 | `ABDM_AUTH_FAILED` | Missing/invalid `X-API-Key` or ABDM session auth failure |
| 404 | `ABHA_INVALID` / `TRANSACTION_NOT_FOUND` | Unknown ABHA, care context, or transaction |
| 409 | `IDEMPOTENCY_PAYLOAD_CONFLICT` / `IDEMPOTENCY_OPERATION_CONFLICT` / `CARE_CONTEXT_CONFLICT` / `CARE_CONTEXT_REPORT_CONFLICT` / `PATIENT_IDENTITY_CONFLICT` | Conflict on idempotency key or clinical identity |
| 413 | `PAYLOAD_TOO_LARGE` | Request exceeds `MAX_REQUEST_BODY_BYTES` |
| 422 | `FHIR_VALIDATION_FAILED` (on `/records*`) / `VALIDATION_FAILED` (other routes) | Schema/payload validation error |
| 503 | `ABDM_TEMPORARILY_UNAVAILABLE` / `CIRCUIT_OPEN` | Upstream ABDM outage or open circuit breaker |

## 4. Reference Mock Clients
- iMagic Neo: `python mock_client/mock_imagic_client.py`
- MistiqRad: `python mock_client/mock_mistiqrad_client.py`
