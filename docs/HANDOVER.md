# Medtatvaa ABDM Gateway: handover

Last updated: 2026-12-13. Contains no secrets. The sandbox client ID and secret live only in each developer's local `.env` and must never be committed or pasted into chats or AI tools.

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
| Bridge visible to ABDM (`GET /bridge-services`: active, URL set) | Done |

## 4. Not done / needs a decision

1. **No HIP linked to the client ID yet.** `GET /bridge-services` returns `services: []`. See section 5.
2. **Live M2 run** (discover, link, consent, HI request from the PHR app) is blocked on item 1.
3. **`DiagnosticReport.media`** is omitted (NRCeS imaging profile says 1..*); the validator defers it with a warning. Medtatvaa must say: PDF only, or images too. The PDF is currently generated from findings/impression, not a stored clinic PDF.
4. **SMS OTP delivery** for user-initiated linking is a stub (`app/services/otp_sender.py` raises outside local/test). Needs Medtatvaa's SMS provider and DLT template.
5. **Fidelius not cross-checked** against the official Java Fidelius CLI.
6. **Live-only checks:** real JWKS/`kid`, consent artefact signature format, `link/init` patient shape (object vs list), whether the sandbox accepts `ABDM-1105` for a wrong OTP.
7. **Only one M1 flow is wired** (ABHA address login, mobile OTP). Other flows (Aadhaar OTP, ABHA creation, mobile search, scan and share) are not built. Medtatvaa to confirm which they want.
8. **Process-local state:** token cache and circuit breaker live in memory, so run a single worker per container.
9. **Repo ownership:** GitHub repo is currently on a personal account and public. Make it private and transfer to Medtatvaa. Source briefs (`*.docx`) are gitignored.
10. **Production path** (WASA / safe-to-host audit, production credentials, facility rollout, wiring MistiqRad/iMagic) is out of scope for the intern project (brief section 14).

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
