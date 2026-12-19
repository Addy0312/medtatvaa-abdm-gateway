# Integration plan

Goal: Medtatvaa HIP gateway (M1 + M2) proven against the ABDM sandbox, then handed over.
Role: Health Information Provider. Out of scope: M3/HIU, production credentials, WASA, wiring MistiqRad/iMagic.
Updated: 2026-12-15. Progress: 14 of 16 steps done (88%).

| # | Step | Status | Evidence |
|---|---|---|---|
| 1 | Internal API, canonical report, transaction/idempotency model | done | 447 tests, `docs/openapi.json` |
| 2 | FHIR R4 NRCeS bundle build and strict validation | done | `validate_fhir_bundle.py`: 0 blocking errors |
| 3 | Fidelius crypto and paginated encrypted push | done | `fidelius_selfcheck.py` 25/25, pagination test |
| 4 | M2 callbacks, consent, retry, DLQ | done | paths match NHA's official 24-operation list |
| 5 | Security hardening and PHI-safe logs | done | audit commit `a696aaf` |
| 6 | Docker + PostgreSQL 16 | done | 9 migrations applied, API verified in containers |
| 7 | Sandbox session auth | done | `docs/sandbox-evidence.md` |
| 8 | Bridge URL registered | done | PATCH `/bridge/url` returned 202; `/bridge-services` shows active |
| 9 | Live M1: ABHA address login by mobile OTP | done | search/request/verify all 200, 2026-12-12 |
| 10 | Docs, OpenAPI, Postman, `.env.example`, handover | done | `docs/HANDOVER.md` |
| 11 | Mock clients | done | `mock_client/` |
| 12 | Link a HIP (HFR facility) to the client ID | done | `IN3310002483` (`Medtatvaa Demo Imaging`) active in `/bridge-services` |
| 13 | Live M2: HIP link + consent + HI request + encrypted push | done | Live `on-generate-token`, `on_carecontext` (`is_linked=1`), `consent/notify` (`GRANTED`), and `hi/request` (`202`) verified; `curve25519` fix deployed (`dcdfa04`) |
| 14 | Decide `DiagnosticReport.media` and stored PDF | done | Approved in `Intern_Next_Steps_Checklist.docx` §3: structured FHIR + PDF in v1, no full DICOM transfer |
| 15 | SMS OTP provider for linking | blocked | Production-only: needs Medtatvaa SMS provider & TRAI DLT template |
| 16 | Clean-machine check, repo transfer, walkthrough | in progress | Clean-machine Docker check passed; git push, repo transfer & walkthrough demo remaining |

Blocked means waiting on something only a person can provide; the file names it.
