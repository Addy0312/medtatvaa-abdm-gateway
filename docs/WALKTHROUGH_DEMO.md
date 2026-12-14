# Medtatvaa ABDM Gateway — Final Walkthrough & Demo Guide

This guide is a step-by-step script for the final handover walkthrough to Medtatvaa (Brief §12.1 & §16).

## 1. Architecture & Repository Tour (5 min)
- **Boundary:** MistiqRad / iMagic Neo call only our versioned internal API (`/api/v1/*`); all ABDM v3 protocol, NRCeS FHIR R4 6.5.0 mapping, Fidelius Curve25519/AES-256-GCM encryption, and async callbacks stay isolated inside this gateway.
- **Key Docs:**
  - `README.md` — quickstart & stack overview
  - `docs/ARCHITECTURE.md` — Direct ABDM v3 vs. NHA Wrapper decision, 9-table persistence model, security/resilience controls
  - `docs/INTEGRATION_GUIDE.md` — how MistiqRad / iMagic Neo call `/api/v1/*`
  - `docs/FHIR_MAPPING.md` — field-by-field canonical JSON → NRCeS FHIR R4 mapping
  - `docs/CONFIGURATION_AND_RUNBOOK.md` — env vars, health probes, DLQ replay, troubleshooting
  - `docs/HANDOVER.md` & `INTEGRATION-PLAN.md` — current status, open company decisions, and production checklist
  - `docs/openapi.json` & `docs/Medtatvaa_Gateway_Postman_Collection.json` — OpenAPI 3.1 + Postman v2.1 collection

## 2. Clean Startup Demo (3 min)
```bash
cp .env.example .env      # fill ABDM_CLIENT_ID, ABDM_CLIENT_SECRET, ABDM_HIP_ID
docker compose up -d --build
curl http://localhost:8000/api/v1/health
curl http://localhost:8000/api/v1/health/ready
```
Show Swagger UI at `http://localhost:8000/docs` (automatically disabled outside `local`/`test`).

## 3. Automated Quality & Offline Verification (2 min)
```bash
source venv/bin/activate
ruff check .
mypy app
pytest -q                                        # 446 passed, 1 skipped
python scripts/fidelius_selfcheck.py             # 25/25 oracle checks + AES-GCM
python scripts/validate_fhir_bundle.py docs/samples/day17-diagnostic-report-bundle.json
python scripts/sandbox_e2e_check.py              # Full M2 E2E harness
```

## 4. Live ABDM Sandbox Demo (5 min)
1. Start `ngrok http 8000` and register the public URL:
   `python scripts/register_bridge_url.py https://<your-ngrok-domain>` → `HTTP 202`.
2. **M1 (ABHA v3 Mobile OTP):** Live verified against `abhasbx.abdm.gov.in` (`search` → `request/otp` → `verify`, see `docs/sandbox-evidence.md`).
3. **M2 (HIP-Initiated Linking + Consent + Encrypted FHIR Transfer):**
   - Submit canonical ultrasound report via `POST /api/v1/records/diagnostic-report` (`202 Accepted`).
   - Trigger `POST /api/v1/care-contexts/hip-link` → ABDM calls back `on-generate-token` (`200 OK`) and `on_carecontext` (`200 OK`, `is_linked = 1`).
   - Open `https://phrsbx.abdm.gov.in` → refresh records → ABDM sends `consent/request/hip/notify` (`GRANTED`) and `hip/health-information/request` → gateway assembles/validates FHIR R4 bundle, encrypts with Fidelius, pushes to HIU `dataPushUrl`, and dispatches `health-information/notify`.

## 5. Production Path Items (Out of Intern Scope — Handed Over to Medtatvaa)
1. **SMS OTP provider & TRAI DLT template** for `app/services/otp_sender.py` (user-initiated linking).
2. **Real clinic PDFs & optional `DiagnosticReport.media`:** v1 uses structured NRCeS FHIR + generated PDF without full DICOM transfer (approved per `Intern_Next_Steps_Checklist.docx` §3).
3. **Additional M1 flows** (if needed beyond live-verified ABHA Address Mobile OTP: Aadhaar OTP, ABHA creation, Scan & Share) and **NHA Production Exit / CERT-In WASA**.
