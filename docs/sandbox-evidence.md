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
5. **Live ABDM M2 HIP Registration & HIP-Initiated Linking (`dev.abdm.gov.in` ↔ ngrok ↔ Docker Gateway ↔ PostgreSQL 16)**
   - Facility `IN3310002483` (`Medtatvaa Demo Imaging`) linked to Bridge `SBX_<REDACTED>` (`GET /api/hiecm/gateway/v3/bridge-services` → `200 OK`, `types: ["HIP", "HIU"]`, `active: true`).
   - `POST /api/v1/records/diagnostic-report` → `202 Accepted` (care context `US-LIVE-158164` persisted).
   - `POST /api/v1/care-contexts/hip-link` → outbound `POST /api/hiecm/v3/token/generate-token` → live ABDM (`13.203.245.166`) callback `POST /api/v3/hip/token/on-generate-token` → `200 OK` (180-day `link_token` stored in Postgres `link_tokens`).
   - Outbound `POST /api/hiecm/hip/v3/link/carecontext` (with `patient: [...]` list & 14-digit `abhaNumber`) → live ABDM (`13.203.245.166`) callback `POST /api/v3/link/on_carecontext` → `200 OK` (`care_contexts.is_linked = 1` in Postgres for `US-LIVE-158164`).
   - Live ABDM PHR (`phrsbx.abdm.gov.in`) callbacks received over ngrok:
     - `POST /api/v3/consent/request/hip/notify` (`65.0.113.207`) → `202 Accepted` (`consent_id: 401a135d-4f30-4778-a6d3-30bb28f8252f`, `GRANTED` persisted in Postgres).
     - `POST /api/v3/hip/health-information/request` (`13.203.243.253`) → `202 Accepted` (`abdm_request_id: 405b7751-33ee-48f5-8d26-03197cc17ee1`; surfaced lowercase `"curve25519"` and X.509 SPKI / `doneAt` format quirks, fixed in `dcdfa04` and `6938544`).
   - **Full Live End-to-End Encrypted Transfer (`US-LIVE-7CC223`):**
     - `POST /api/v3/link/on_carecontext` (`13.203.243.253`) → `200 OK`
     - `POST /api/v3/consent/request/hip/notify` (`65.0.113.207`) → `202 Accepted` (`GRANTED`)
     - `POST /api/v3/hip/health-information/request` (`13.203.245.166`, `abdm_request_id: 8eec9eec-3d6e-42c5-a5a3-8efc70d6da91`) → `202 Accepted` → Fidelius X.509 SPKI + AES-256-GCM encrypted FHIR R4 bundle pushed & accepted by live NHA HIU + `health-information/notify` accepted → Postgres `health_information_requests.status = 'TRANSFERRED'`, `entries_pushed = 1`, `error_code = NULL`.
   - **Live ABHA Sandbox PHR Rendered Imaging Report (`phrsbx.abdm.gov.in`):**

![Live ABHA Sandbox PHR Rendered Imaging Report](evidence/live-phr-imaging-report.png)

6. **Public HTTPS Ingress → Docker Gateway → PostgreSQL 16**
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
