# Medtatvaa ABDM Gateway: handover

Last updated: 2026-12-15. Contains no secrets. The sandbox client ID and secret live only in each developer's local `.env` and must never be committed or pasted into chats or AI tools.

## 1. What this is

A standalone ABDM gateway for Medtatvaa Healthkare Pvt. Ltd. It sits between the clinic software (MistiqRad, iMagic Neo) and ABDM. Role: **HIP only** (Health Information Provider).

- **M1** (ABHA verification): live-tested against the ABHA v3 sandbox.
- **M2** (discovery, linking, consent, FHIR R4 report, encrypted transfer): fully built and tested against a fake ABDM server and in-process; live run is waiting on one portal step (section 5).
- **M3** (HIU, fetching records from other providers): out of scope per the brief.

Stack: Python 3.12, FastAPI, Pydantic v2, async SQLAlchemy 2.0, Alembic, PostgreSQL 16 (verified in Docker) or SQLite for dev, httpx, cryptography, Docker Compose.

Docs to read next: `ARCHITECTURE.md`, `INTEGRATION_GUIDE.md`, `FHIR_MAPPING.md`, `CONFIGURATION_AND_RUNBOOK.md`, `sandbox-evidence.md`, and `../INTEGRATION-PLAN.md`.

## 2. Run it

```bash
cp .env.example .env        # fill ABDM_CLIENT_ID / ABDM_CLIENT_SECRET with sandbox values
docker compose up -d --build
curl http://localhost:8000/api/v1/health
```

Compose starts PostgreSQL 16 (host port 5433) and the gateway (port 8000, migrations run on start). For ABDM callbacks you need a public HTTPS URL (e.g. `ngrok http 8000`), then `python scripts/register_bridge_url.py https://<your-domain>`.

Verification commands: `ruff check .`, `mypy app`, `pytest` (446 passed, 1 skipped at time of writing).

## 3. What is done and verified

| Area | Status |
|---|---|
| Internal API `/api/v1` (patients, care contexts, reports, transactions, ABHA, HIP link, DLQ, health) | Done, tested, on real Postgres 16 |
| Idempotency (`x-idempotency-key`, REQUEST-ID, payload-hash 409) | Done |
| ABDM v3 callbacks (discover, link init/confirm, HIP link, consent notify, HI request) | Done; paths checked against NHA's official M2 operation list |
| FHIR R4 NRCeS DocumentBundle build + strict validator | Done (see gap on `media`, section 4) |
| Fidelius crypto (Curve25519, HKDF, AES-GCM) + paginated encrypted push | Done; self-check 25/25 |
| Security (webhook JWT/JWKS, consent signature, API key, SSRF guard, PHI log redaction, fail-closed prod config) | Done in code; not yet exercised with live ABDM-signed tokens |
| Retry, circuit breaker, dead-letter queue | Done |
| **Live** session auth, bridge URL registration (HTTP 202), ABHA v3 cert + OTP login | Done, evidence in `sandbox-evidence.md` |
| **Live** M2 HIP facility (`IN3310002483`), HIP linking (`on-generate-token` + `on_carecontext` → `is_linked=1`), inbound consent (`GRANTED`) & HI request (`202`) | Done, evidence in `sandbox-evidence.md` |
| Clean-machine Docker check (`.env.example` only, fresh clone) | Done |

### M1 Supported vs. Not Included Matrix (per `Intern_Next_Steps_Checklist.docx` §3 & §10.C)

| M1 Flow | Status in v1.0.0 | Notes |
|---|---|---|
| ABHA Address verification/login (Mobile OTP) | **Implemented & live-verified** | Tested live on `abhasbx.abdm.gov.in` (`search` → `request/otp` → `verify` → `200 OK`, `kycStatus: VERIFIED`) |
| ABHA Address verification (Aadhaar OTP) | Not included in v1 | Client supports `otp_system="aadhaar"`, not live-tested |
| New ABHA creation (Aadhaar OTP) | Not included in v1 | Out of initial PoC |
| ABHA card / profile download | Not included in v1 | Basic profile returned on verify |
| Scan & Share (QR desk flow) | Not included in v1 | Out of initial PoC |

### Approved Technical Decisions (per `Intern_Next_Steps_Checklist.docx` §3)
- **Direct Python ABDM v3 integration:** Approved (Java NHA Wrapper not required).
- **M2 report content:** Structured NRCeS FHIR R4 diagnostic report + final PDF approved; full DICOM image transfer excluded in v1 (`StudyInstanceUID` preserved for future `ImagingStudy`/image references).

## 4. Not done / company-side items

1. **Final live PHR refresh after `curve25519` fix:** Live ABDM PHR sent `consent/request/hip/notify` (`GRANTED`) and `hip/health-information/request` (`202 Accepted`) with lowercase `"curve25519"`; the case-sensitivity fix is deployed (`dcdfa04`) and ready for one final refresh click on `phrsbx.abdm.gov.in`.
2. **SMS OTP delivery** for user-initiated linking is a stub (`app/services/otp_sender.py` raises outside local/test). Needs Medtatvaa's SMS provider and TRAI DLT template.
3. **Real clinic PDFs / optional `DiagnosticReport.media`:** Per §3 of the checklist, v1 uses structured FHIR + generated PDF without full DICOM transfer; `DiagnosticReport.media` (`1..*`) stays deferred with a warning until Medtatvaa supplies real clinic PDFs/images.
4. **Fidelius cross-check** against the official Java Fidelius CLI (internal oracle checks pass 25/25).
5. **Live-only production checks:** real ABDM JWKS/`kid` rotation, consent artefact RSA signature verification, `link/init` patient shape, and `ABDM-1105` wrong-OTP code.
6. **Process-local state:** token cache and circuit breaker live in memory, so run a single worker per container.
7. **Repo ownership & push:** Push local commits, make the GitHub repo private, and transfer ownership to Medtatvaa. Source briefs (`*.docx`) and `.github/skills/` are gitignored.
8. **Production path** (WASA / safe-to-host audit, production credentials, facility rollout, wiring MistiqRad/iMagic) is out of scope for the intern project (brief section 14).

## 5. Exact steps to finish M2

1. On the sandbox HFR portal (`hspsbx.abdm.gov.in`), finish registering a facility. A draft facility already exists (`Medtatvaa Demo Imaging`, ID ends in 83); its eSign step was failing with "incorrect OTP" and should be retried.
2. Open that facility's **Software Linkage**, enter the Bridge ID shown on the ABDM sandbox portal (the `SBX_...` client ID), give a short HIP name, click Register HIP.
3. Set `ABDM_HIP_ID` and `DEFAULT_FACILITY_ID` in `.env` to the facility's `IN...` ID, then `docker compose up -d --build gateway`.
4. Confirm `GET /api/hiecm/gateway/v3/bridge-services` now lists the service.
5. Seed a synthetic patient, care context and report through `/api/v1`, then from the ABHA sandbox PHR app: search the facility, discover, link (OTP is printed in the gateway log in local mode), grant consent, fetch records.
6. Save redacted request/response evidence in `docs/sandbox-evidence.md`.

## 6. Standing rules for whoever works on this next

- Read the live docs at https://docs.abdm.gov.in/ before any ABDM-facing change; specs move. Live testing already caught one wrong endpoint path that mocks could not.
- Never commit `.env` or real credentials. `.env.example` holds placeholders only.
- Keep `pytest`, `ruff check .` and `mypy app` green. Prove changes with a real app run and list what was not verified.
- Idempotency is a design pillar: identical replays are accepted, a changed body under the same key returns 409.
- `ABDM_BASE_URL` must not end with `/gateway`.
- ABDM/Fidelius uses Weierstrass Curve25519 (65-byte uncompressed key), not RFC 7748 X25519.
- Commit locally with the repo's configured identity; do not push unless the owner asks.
