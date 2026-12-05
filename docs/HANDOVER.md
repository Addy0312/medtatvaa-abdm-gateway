# Medtatvaa ABDM Gateway: full handover context

Written Dec 6, 2026 (about 3:40 AM IST), by the Instinct task agent that has been running Days 15 to 19 and the v3 migration for Aditya Tiwari.
State described: GitHub `master` = `9737556` (v3 migration), 396 tests passing.
Updated later the same morning: Aditya sent both source briefs (docx); sections 1, 2, 8, 9, 10 and 12 were checked and corrected against them.
Repo: https://github.com/Addy0312/medtatvaa-abdm-gateway
Contains no secrets. The sandbox client ID and secret are NOT in this file and must never be pasted into any AI tool or committed.

---

## 1. What the project is

A standalone ABDM (Ayushman Bharat Digital Mission) gateway for Medtatvaa Healthkare Pvt. Ltd. It sits between the clinic software (MistiqRad and iMagic Neo, ultrasound reports) and ABDM. Aditya is building it as an intern project for Medtatvaa. Final handover (Day 40) is to Medtatvaa.

- Role: HIP side only (Health Information Provider). M1 = ABHA verification. M2 = discovery, linking, consent, FHIR R4 diagnostic report, encrypted data transfer. M3 (HIU) is out of scope.
- Stack: Python, FastAPI 0.115, Pydantic v2, async SQLAlchemy 2.0, Alembic, SQLite for dev (`gateway.db`), Postgres (asyncpg) as the production target, Docker and docker-compose, pytest + pytest-asyncio, httpx, cryptography.
- Design pillars from the briefs: versioned internal API `/api/v1`, one canonical ultrasound report payload, stable Medtatvaa error codes, a `GatewayTransaction` state model, idempotency (header `x-idempotency-key` on the internal API, REQUEST-ID on ABDM callbacks), idempotent callbacks, mock iMagic/MistiqRad clients.
- Source briefs (received Dec 6): `ABDM_Intern_Project_Brief.docx` (v1.0, Oct 31 2026) and `Medtatvaa_ABDM_Gateway_Technical_Architecture_Guidance.docx` (Nov 2026). This file was checked against both on Dec 6. Whether the docx originals go into the repo is Aditya's call: the repo is currently PUBLIC (see issue 16). The brief says to verify the exact ABDM crypto spec against current docs before coding.
- Aditya's machine: Windows, `D:\Projects\medtatvaa-abdm-gateway`, a venv, Python 3.12, PowerShell.

## 2. The 40-day roadmap and where we are

| Phase | Days | Content | Status |
|---|---|---|---|
| 0 Scaffolding, models, DB | 1 to 3 | config, async SQLAlchemy, Alembic, canonical schemas, error codes | Done (Aditya, before Instinct joined) |
| 1 Internal API + Docker | 4 to 7 | transaction/idempotency service, `/api/v1` endpoints, OpenAPI + Postman export, Docker | Done (Aditya) |
| 2 ABDM auth + M1 | 8 to 10 | session manager, AbdmClient, ABHA verify/OTP, sandbox CLI, mock iMagic client | Done as a **mock**; session manager is real and verified (see 5) |
| 3 M2 discovery/linking/consent | 11 to 14 | discover, user-initiated linking, HIP-initiated linking, consent | Done (Aditya) in v0.5 style, **rewritten to v3 on Dec 6** |
| 4 FHIR R4 (NRCeS) | 15 to 18 | report persistence, base builders, document bundle, profile validator | Done (Days 15 to 18) |
| 5 Crypto + data transfer | 19 to 24 | Fidelius crypto, HI request, encrypted push, notify, E2E tests | Day 19 done. **Days 20 to 24 not started** |
| 6 Hardening | 25 to 32 | webhook security, retry/dead-letter, idempotency audit, PHI log masking, Postgres verification, circuit breaker/probes, more mock clients, security audit | Not started |
| 7 Certification, docs, handover | 33 to 40 | live NHA sandbox runs, OpenAPI 3.1 + Postman, integration guide, runbook, coverage over 95%, ruff/mypy, v1.0.0 tag, handover | Not started |

Next step: Aditya says "Day 20". Nothing past Day 19 has been started.

The day numbers are Aditya's working roadmap (shared Nov 24); the briefs themselves define phases without day numbers. Brief phases: 0 research and setup, 1 mock gateway, 2 M1 sandbox, 3 M2 linking, 4 FHIR report, 5 M2 data sharing, 6 hardening and handover. They line up with the table above; the brief's acceptance criteria (its section 12) matter more to Medtatvaa than the calendar.

## 3. Timeline of delivered work (git history, newest first)

| Commit | Date | What |
|---|---|---|
| `9737556` | Dec 6 | v3 migration of all M2 flows (see section 6). 396 tests |
| `fd90fba` | Dec 6 | Session endpoint moved to v3 `/api/hiecm/gateway/v3/sessions`, sandbox credential check script. 379 tests. Aditya ran the check on his laptop: Outcome OK, ExpiresIn 1200 |
| `52a97bd` | Dec 6 | Day 19: Fidelius Curve25519 keypair + ECDH core (`app/services/fidelius_curve.py`). 371 tests |
| `6a4f92b` | Dec 6 | Day 18: strict NRCeS DocumentBundle validator (`app/services/fhir_validator.py`). 159 tests |
| `dde14e5` | Nov 26 | Day 17: DiagnosticReportRecord document bundle assembler. 75 tests |
| `6ebfe62` | Nov 26 | Day 16: NRCeS base resource builders. 53 tests |
| `9a9bd0a` | Nov 26 | Day 15: canonical diagnostic report persistence (`DiagnosticReportStore`). 40 tests |
| `a289247` | Nov 24 | Day 14: consent notification + artefact storage |
| `07817e9` | Nov 23 | Day 13: HIP-initiated linking |
| `1b4fc14` | Nov 23 | Day 12: user-initiated linking + OTP |
| `d941bd8` | Nov 14 | Day 11: discovery |
| `8bcfcd2` and earlier | Nov 11 to 14 | Days 1 to 10 (scaffolding, API, Docker, session manager, M1 mock, sandbox CLI) |

Patches were delivered one per day as `.txt` files, applied by Aditya with `git apply`, then committed and pushed by him. Each patch came with a commit message block and an evidence log (`docs/dayNN-tests.txt`, `docs/dayNN-verification.md`).

## 4. What each part does today (v1.0.0 working tree)

Layout: `app/abdm` (session manager, v3 client), `app/api/v1` (internal API), `app/api/v3` (ABDM callbacks), `app/services`, `app/schemas`, `app/models/entities.py`, `migrations/versions`, `scripts`, `mock_client`, `tests`, `docs`.

**Internal API `/api/v1`**: health, patients, care contexts (including `POST /care-contexts/hip-link`), records (diagnostic report submit), transactions, ABHA (mock).

**ABDM session**: `app/abdm/session.py`. Posts to `/api/hiecm/gateway/v3/sessions` with REQUEST-ID, TIMESTAMP, X-CM-ID and `grantType: client_credentials`. Caches the token (expiresIn default 1200). Handles 200 and 202, ABDM error codes, and the HTML 403 WAF block. Never logs secrets.

**ABDM v3 client**: `app/abdm/client.py`. Every outbound call sends Authorization Bearer, REQUEST-ID, TIMESTAMP, X-CM-ID, plus X-HIP-ID and X-LINK-TOKEN where the docs list them. Retries once on 401 after clearing the token cache. Never raises on transport errors: returns a dict with status 503 (no retry or queue yet). Drops null top-level fields. Methods: on-discover, on-init, on-confirm (user-initiated linking), generate-token, link/carecontext, consent on-notify, PATCH bridge URL.

**ABDM inbound routes** (served at the bridge URL registered with ABDM; all need a `REQUEST-ID` UUID header, answer 202/200 quickly, work in a background task, are idempotent on REQUEST-ID):
- `POST /api/v3/hip/patient/care-context/discover`
- `POST /api/v3/hip/link/care-context/init`
- `POST /api/v3/hip/link/care-context/confirm`
- `POST /api/v3/hip/token/on-generate-token`
- `POST /api/v3/link/on_carecontext`
- `POST /api/v3/consent/request/hip/notify`

**Linking**: user-initiated flow with a random 6-digit OTP, 15 minute expiry, 3 wrong attempts lock the session. HIP-initiated flow uses link tokens (generate-token, store the token in `link_tokens`, valid 180 days, then link/carecontext with X-LINK-TOKEN, result on `on_carecontext`).

**Consent**: stores GRANTED artefacts (`consent_artefacts`), handles REVOKED, EXPIRED and DENIED, `get_valid_consent` only returns GRANTED and not past `dataEraseAt`.

**FHIR**: builders for NRCeS 6.5.0 profiles, bundle assembler (Composition `DiagnosticReportRecord`, Patient, Practitioner, Organization, DiagnosticReport Imaging, Observations, PDF presentedForm), strict structural validator with many error codes.

**Crypto**: `fidelius_curve.py`, Weierstrass form of Curve25519, ECDH shared secret, key/nonce encoding. HKDF and AES-GCM are not written yet (Day 20).

**DB tables**: `gateway_transactions`, `care_contexts`, `link_sessions` (with `attempts`), `link_tokens`, `consent_artefacts`, `diagnostic_reports`. Migrations run clean on an empty DB, up to `20261206_0021`.

**Scripts**: `check_sandbox_credentials.py` and `verify_sandbox_auth.py` (session check), `register_bridge_url.py` (registers the public callback URL), `export_docs.py` (OpenAPI + Postman), `fidelius_selfcheck.py`, FHIR sample generators and validator CLI.

## 5. Sandbox setup facts (no secrets)

- Base URL: `https://dev.abdm.gov.in`. Consent manager ID: `sbx`.
- Aditya has a real sandbox client ID and secret (prefix `SBX_`). The session endpoint accepted them (Outcome OK). They live only in his `.env` and in the Instinct vault. `.env` and `*.db` are in `.gitignore`. Full git history was checked on Dec 6: no `.env`, keys or credential values committed.
- `.env.example` holds mock placeholders only.
- Instinct's server cannot call ABDM: `dev.abdm.gov.in` returns an HTML 403 "Request blocked" to its IP. Every live ABDM call must be run from Aditya's laptop or a deployed host.
- Still needed before ABDM can call back: (1) a public https URL for the app (tunnel or deployed host), (2) `ABDM_HIP_ID` in `.env` set to the HIP ID linked to his client ID (the code default `SBX-FACILITY-001` is a placeholder), (3) run `python scripts/register_bridge_url.py https://<public-host>`. ABDM sends all callbacks to that one URL. Optional: `LINK_OTP_TEST_VALUE` for a fixed OTP in local/test only.

## 6. The Dec 6 v3 migration (why and what)

ABDM docs: https://docs.abdm.gov.in/docs/hiecm/v3/milestones/m2 and the per-endpoint pages under `https://docs.abdm.gov.in/docs/hiecm/v3/api/m2/endpoints/`. Also https://docs.abdm.gov.in/skills/abdm-m2/SKILL.md and `references/integrate.md`, `design.md`, `test.md` under it.

Everything in the repo was v0.5 style (`/v0.5/...` paths, requestId and timestamp in bodies, `resp.requestId`). Aditya asked for v3 everywhere. Key v3 differences: REQUEST-ID and TIMESTAMP are headers; callbacks echo `response.requestId`; error codes are strings like `ABDM-1001`; HIP-initiated linking uses link tokens instead of users/auth init/confirm and add-contexts. Old routers, the old users/auth client calls, and a duplicate `app/schemas/abdm/client.py` were removed. A hardcoded OTP `123456` that every link session accepted was removed.

## 7. Known issues: fixed

- Day 15 repairs: destructive migration risk and asyncpg test skip handled (see `docs/day15-repair-verification.md`). A `gateway.db` where the old migration `734706997e4e` already ran should be backed up first.
- Session endpoint moved to v3 (`fd90fba`).
- All M2 paths and payloads moved to v3 (`9737556`).
- Hardcoded OTP `123456` removed; random OTP with lockout.
- Idempotency added to link init/confirm routes (they used to 500 on duplicate requests).
- Outbound bodies no longer carry `null` fields.
- Day 17 image gap: the DiagnosticReportImaging profile wants `media 1..*`. Reported as a deferred warning by the validator (not an error). **Not fixed**, see below.

## 8. Known issues: NOT fixed (be honest with Medtatvaa about these)

1. **No inbound authentication.** The gateway does not verify the Bearer token (JWT) ABDM sends on callbacks, and does not verify the consent artefact `signature`. Anyone who finds the callback URL could post fake callbacks. Must be done in Hardening (Days 25 to 32) at the latest, before any real use. The brief (its section 7) makes callback authenticity validation a MANDATORY acceptance rule, not an option.
2. **ABHA / M1 is a local mock.** `app/services/abha_service.py` and `/api/v1/abha` make no ABDM call. Real ABHA v3 (host `https://abhasbx.abdm.gov.in/abha/api/v3/`, encrypted OTP/Aadhaar flows) is not built. Aditya chose to leave it out of the v3 migration. No day is assigned. Suggested: before Day 20 or at the latest at Day 33. Note: the brief's acceptance criteria require at least one agreed M1 ABHA workflow demonstrated end-to-end in the sandbox, so a real M1 flow is required for handover, not optional. Which M1 flows Medtatvaa selected for the proof-of-concept must be confirmed with them before building this.
3. **Link OTP SMS is a stub** (`app/services/otp_sender.py`). Outside local/test it raises and the OTP is not delivered, so real user-initiated linking cannot complete for a patient yet. Also the patient display name in on-confirm is a placeholder ("Medtatvaa Patient").
4. **Imaging media gap (Day 17).** DiagnosticReport `media` is not populated. Waiting for Aditya to say whether the clinic workflow has images to attach. Real HL7 validation was clean except this.
5. **Nothing has been run live against the ABDM sandbox** beyond the session call. All callbacks and outbound calls are tested only against a fake ABDM server.
6. **Postgres never tested.** SQLite only. Windows and Python 3.12 (Aditya's setup) were not tested by Instinct (Instinct tested on Linux, Python 3.10). The architecture guidance says SQLite is development-only and Postgres is preferred once persistence is real.
7. **Error code `ABDM-1105`** is used for wrong or locked OTP, but the spec defines it only as "Duplicate Confirm request". The spec lists no code for a wrong OTP. Needs a check against the sandbox.
8. **Link init `patient` shape** is read as one object (as the spec field list shows). If the live sandbox sends a list, init will return 422. Check on first live call.
9. **No retry, queue or dead-letter** for outbound ABDM calls. A failed callback is logged and lost. (Planned Days 25 to 32.)
10. **Inbound `GatewayTransaction` rows stay in status CREATED** after processing. Cosmetic, but the transaction status endpoint will not reflect callback progress.
11. **No terminology validation** (SNOMED, LOINC) and no full FHIRPath/IG validation. Identifier namespaces (HFR/HPR) are config placeholders; real ones needed at deployment.
12. **`.env.example` was out of date and the repo had no README.** Fixed Dec 6: one docs patch adds README, `AGENTS.md`, this file as `docs/HANDOVER.md` and a refreshed `.env.example`. Still open: internal `/api/v1` authentication was not reviewed.
13. **Crypto not constant-time**, not yet cross-checked against the Java Fidelius CLI. Day 20 onward needs a cross-run.
14. The weekly "restructure the codebase" pass Aditya asked for has not been done.
15. Commit scope: Day 15 used `m3`; older history uses `m2`. Aditya may rename.
16. **The GitHub repo is PUBLIC on Aditya's personal account.** Two consequences. The briefs and any Medtatvaa-internal detail become world-readable the moment they are committed, so the docx originals were left out of the Dec 6 docs patch until Aditya decides (make the repo private, or get Medtatvaa's OK). And the brief's handover checklist wants the final repository owned by Medtatvaa, so an ownership transfer is part of Day 40.
17. **Wrapper-vs-direct evaluation not recorded.** The architecture guidance required a Phase 0 written recommendation: official NHA ABDM Wrapper under FastAPI vs direct ABDM integration. The repo is a direct implementation (option B). Whether Medtatvaa formally approved that choice is not recorded; confirm before handover.

## 9. Plan for the remaining days (phase gates below are from the briefs; the day numbers are Aditya's Nov 24 roadmap)

- **Day 20**: HKDF and AES-256-GCM for Fidelius-compatible encryption, on top of Day 19. Verify against ABDM's spec and, if possible, the Fidelius CLI. Cross-check with `eka-care/abdm-ecdh` conventions.
- **Days 21 to 24**: data transfer. ABDM v3 data flow endpoints: inbound `/api/v3/hip/health-information/request`, then the on-request ack, encrypted bundle push to the HIU data push URL, then transfer notification, then end-to-end tests with the mock client. Endpoint paths under `/api/hiecm/data-flow/v3/...` must be re-read from the docs before coding. Brief phase 5 gate: a repeatable end-to-end synthetic report exchange must pass.
- **Days 25 to 32 (hardening)**: webhook security (JWT verification, consent signature, see issue 1), retry and dead-letter, idempotency audit, PHI log masking, Postgres verification, circuit breaker, health probes, more mock clients, security audit.
- **Days 33 to 40**: live NHA sandbox runs (certification), OpenAPI 3.1 and Postman, integration guide, runbook, coverage over 95%, ruff and mypy clean, `v1.0.0` tag, handover to Medtatvaa. Brief deliverables also due by the end: architecture document, configuration guide, troubleshooting guide, field-by-field FHIR mapping doc, and a recorded or live walkthrough for Medtatvaa.
- **Somewhere before handover**: real ABHA M1 (issue 2; confirm with Medtatvaa which M1 flows they selected), inbound callback authentication (issue 1), and the repo ownership/visibility decision (issue 16).

## 10. What "complete" means on Day 40 (v1.0.0)

Treat all of these as the exit criteria:
1. Full M1 and M2 HIP flow passes in the live ABDM sandbox: ABHA verification (real), discovery, user-initiated linking, HIP-initiated linking, consent, health information request, encrypted transfer, transfer notification.
2. Inbound callbacks are authenticated (JWT and consent signature) and idempotent. Outbound calls retry with backoff, with dead-letter for failures.
3. No PHI or secrets in logs. Security audit done.
4. Postgres verified (migrations up/down/up on a clean DB). Docker image runs from a clean checkout.
5. Tests: coverage over 95%, ruff and mypy clean, all tests pass on Windows/3.12 and on Linux.
6. Docs: OpenAPI 3.1, Postman, integration guide, runbook, handover notes. README and an up-to-date `.env.example`.
7. FHIR bundles pass the validator and the imaging media question is settled.
8. Tag `v1.0.0` and hand over to Medtatvaa.
(Source for the day plan: the roadmap Aditya shared on Nov 24, distilled by Instinct. The exact certification checklist lives in his two docx briefs, which Instinct has only as the distilled roadmap.)

## 11. Aditya's standing rules (how work must be done)

These are his own words and instructions to Instinct. Any tool or agent continuing the work should follow them.
- **One day at a time, only on his go.** "Do not start working on your own." Work starts only when he says "Day N". Fixes to a day must not include the next day's work. Complete and verify the current day before moving on. Deliver all deliverables listed in the requirements, not only code.
- **Code comes from Gemini or z.ai in the browser.** Instinct validates, integrates, tests and sends fix requests back to the AI. (z.ai blocks Instinct's automated browser; Aditya can run those prompts himself.)
- **Verification must prove the code works**, not just pass tests: full test suite, migrations on an empty DB, a real app run (alembic, uvicorn, real HTTP requests), failure cases, and an explicit list of what was NOT verified. Report verification errors immediately.
- **Delivery format**: a patch on top of the pushed master (apply order stated), a `.txt` copy (WhatsApp rejects `.patch`), plain `git apply` (not `git am`), PowerShell steps, and a copyable commit message (conventional style, e.g. `feat(fhir): ... (Day 16)`) in its own message block. Aditya commits and pushes himself.
- **Small progress updates** while a day runs.
- **Roughly weekly** restructure the codebase to keep it production grade.
- **Gemini prompts**: always give the full original file when asking for a re-emit; Gemini rejects large uploads, so changed files are pasted as text in parts.
- For design choices inside the requirements he said "do whatever you want" once; treat that as delegation of small implementation choices, not of scope changes.
- Decisions made: identical resubmission of a diagnostic report replays the stored result, a changed body returns 409 (no overwrite). Crypto is Weierstrass Curve25519 (65-byte `0x04||x||y`), not RFC 7748 X25519. Use v3 style everywhere, no v0.5. Leave real ABHA out of the v3 patch.

## 12. Would this file plus the GitHub repo be enough for Google Antigravity Pro?

Honest answer: **enough to continue the code, not enough to continue the project safely, unless you add a few things.** I have not used Antigravity and I am not claiming exact knowledge of its features. This judgment is based on what any coding agent needs to pick this up.

What works in your favour:
- The repo is in good shape: 396 passing tests, a clear layout, per-day verification docs in `docs/`, and migrations that run on an empty DB.
- An agent that runs on your own machine can run `pytest`, `alembic` and `uvicorn` locally, and can call the ABDM sandbox from your laptop. Instinct's server cannot do that (IP blocked), so this is a real gain for Days 33 to 40.
- This file gives it the history, the rules, the gaps and the exit criteria.

What is missing or risky:
1. **The two briefs.** Now received and checked against this file (Dec 6). The docx originals are not committed because the repo is public (issue 16); give them to the tool as attachments, or commit them only after the repo is private or Medtatvaa agrees. Section 1 and 9 carry their key requirements.
2. **Rules as a file in the repo.** Done in the Dec 6 docs patch: `AGENTS.md` at the repo root holds the rules and this document is `docs/HANDOVER.md`. Otherwise a new agent will start the next day by itself, skip the real-run checks, and not know your patch and commit format. README and `.env.example` were refreshed in the same patch.
3. **Spec reading.** ABDM docs change. Tell the agent to read the live docs at https://docs.abdm.gov.in (the `llms-full.txt` and the `skills/abdm-m2` pages are machine-readable) before each ABDM day, never to rely on memory, and to list every doc inconsistency it finds. The v3 pages already contain small inconsistencies (for example the on-discover page lists X-HIU-ID while the flow text says X-CM-ID).
4. **Workflow conflict to decide.** Your standing rule is that code is generated in Gemini or z.ai and then independently validated. Antigravity writes code itself. If you want to keep the "separate generator and verifier" safety, keep Instinct (or a second pass) as the verifier of whatever Antigravity writes. If you drop the rule, say so explicitly, because it changes who is accountable for the verification.
5. **Secrets.** Never share the `SBX_` pair, `.env`, or the vault with the tool. Give it the variable names only. Keep `.env` out of any workspace it can upload.
6. **Things no tool can know**: your real HIP ID and facility registry namespaces, whether the clinic has images for the ultrasound report (the media gap), the public URL you will use for callbacks, and what Medtatvaa will accept as "done".
7. **Expectation check.** Several remaining items need you, not code: a public URL, the HIP ID, a live sandbox run from your laptop, certification steps with NHA. A coding agent cannot do those for you.

Recommended minimum set to hand over: this file (as `docs/HANDOVER.md`), `AGENTS.md` with section 11, the two briefs, the repo, and a first prompt that says: "Read AGENTS.md and docs/HANDOVER.md. Do not start any day until I say Day N. Start by fixing nothing: run the tests and the real app run and confirm you get 396 passing."
