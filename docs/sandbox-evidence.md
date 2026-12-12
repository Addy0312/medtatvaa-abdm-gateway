# Live ABDM Sandbox Verification Evidence

Recorded: 2026-12-12  
Environment: Docker (`medtatvaa_abdm_gateway` + `medtatvaa_abdm_postgres` PostgreSQL 16) + ngrok HTTPS tunnel  
Credentials: Medtatvaa `SBX_` sandbox credentials loaded from local `.env` (redacted; never committed)

## 1. Verified Live Against ABDM Sandbox (`dev.abdm.gov.in` & `abhasbx.abdm.gov.in`)

1. **Session Authentication (`POST /api/hiecm/gateway/v3/sessions`)**
   - Result: **PASS** — Real Bearer JWT issued by `dev.abdm.gov.in`.
2. **Bridge URL Registration (`PATCH /api/hiecm/gateway/v3/bridge/url`)**
   - Command: `python scripts/register_bridge_url.py https://<ngrok-domain>`
   - Result: **PASS (`HTTP 202 Accepted`)** — Callback base URL registered for all 7 `/api/v3/*` HIP callback routes.
3. **ABHA M1 v3 Public Certificate & RSA-OAEP Encryption (`GET https://abhasbx.abdm.gov.in/abha/api/v3/profile/public/certificate`)**
   - Result: **PASS (`LIVE_ABHA_V3_CERT_OK`, 788-byte PEM fetched, 684-byte base64 RSA-OAEP ciphertext generated)**.
4. **Live ABHA M1 v3 End-to-End Mobile OTP Flow (`abhasbx.abdm.gov.in`)**
   - `POST /abha/api/v3/phr/web/login/abha/search` → **HTTP 200** (`status: ACTIVE`, `authMethods: ["MOBILE_OTP", "AADHAAR_OTP"]`).
   - `POST /abha/api/v3/phr/web/login/abha/request/otp` (REQUEST-ID `320405dc-0971-4a63-9f21-90a35e906641`) → **HTTP 200** (`txnId: c2fb3103-4d75-4f02-87c3-390d39a81680`, SMS OTP delivered to `******8318`).
   - `POST /abha/api/v3/phr/web/login/abha/verify` (REQUEST-ID `9fe00b83-d263-4434-9f0b-5203af997cef`) → **HTTP 200** (`authResult: "success"`, `"message": "OTP verified successfully"`, `kycStatus: "VERIFIED"`, user token & refresh token issued and redacted).
5. **Public HTTPS Ingress → Docker Gateway → PostgreSQL 16**
   - `GET https://<ngrok-domain>/api/v1/health` → `200 OK` (`database: connected`).
   - `POST https://<ngrok-domain>/api/v3/consent/request/hip/notify` → `202 ACCEPTED` (persisted to Postgres 16).

## 2. Verified Locally (E2E Harness, Crypto, FHIR, Tests)

- `pytest -q`: **445 passed, 1 skipped** (`ruff check .` clean, `mypy app` clean).
- `python scripts/sandbox_e2e_check.py`: `PASS: sandbox_e2e_check (consent=OK, fhir=VALID, fidelius_encrypt_decrypt=OK, notify=TRANSFERRED)`.
- `python scripts/fidelius_selfcheck.py`: `PASS: fidelius_selfcheck (keygen=OK, handshake=OK, oracle_checks=25/25, aes_gcm=OK)`.
- `python scripts/validate_fhir_bundle.py docs/samples/day17-diagnostic-report-bundle.json`: `valid=True blocking_errors=0 warnings=1 (DIAGNOSTIC_REPORT_MEDIA_MISSING)`.

## 3. Still Pending Live Execution

1. **Live M2 PHR-initiated roundtrip** (ABHA Sandbox PHR app → Discover → Link Init/Confirm → Consent Notify → HI Request → Encrypted Push → Notify).
2. **Cross-tool Fidelius check** against official Java Fidelius CLI (or `abdm_ecdh`).
