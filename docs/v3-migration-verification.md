# ABDM v0.5 to v3 migration: verification

Base: master fd90fba. Source: https://docs.abdm.gov.in/docs/hiecm/v3/milestones/m2 and the per-endpoint pages.

## Inbound (served by this gateway at the registered bridge URL)
- POST /api/v3/hip/patient/care-context/discover
- POST /api/v3/hip/link/care-context/init
- POST /api/v3/hip/link/care-context/confirm
- POST /api/v3/hip/token/on-generate-token
- POST /api/v3/link/on_carecontext
- POST /api/v3/consent/request/hip/notify

## Outbound (headers: Authorization, REQUEST-ID, TIMESTAMP, X-CM-ID; X-HIP-ID and X-LINK-TOKEN where the spec lists them)
- /api/hiecm/user-initiated-linking/v3/patient/care-context/on-discover
- /api/hiecm/user-initiated-linking/v3/link/care-context/on-init
- /api/hiecm/user-initiated-linking/v3/link/care-context/on-confirm
- /api/hiecm/v3/token/generate-token
- /api/hiecm/hip/v3/link/carecontext
- /api/hiecm/consent/v3/request/hip/on-notify
- PATCH /api/hiecm/gateway/v3/bridge/url (scripts/register_bridge_url.py)

## Verified here
- Full test suite: 396 passed.
- alembic upgrade head on an empty SQLite DB (adds link_sessions.attempts, link_tokens).
- Real uvicorn run against a fake ABDM server: all six inbound routes answer 202/200, outbound calls hit the v3 paths with the right headers, link token flow end to end, OTP confirm, replay, 3-attempt lockout, consent grant/revoke, 422 on missing or bad REQUEST-ID, v0.5 routes return 404, no token or secret in the app log.

## Not verified
- Any live call to the ABDM sandbox (dev.abdm.gov.in blocks this server's IP).
- Inbound bearer token (JWT) verification and consent signature verification are not implemented.
- Real SMS delivery of the link OTP (app/services/otp_sender.py is a stub outside local/test).
- Postgres, Windows, Python 3.12.
- Error code ABDM-1105 is used for wrong or exhausted OTP; the spec defines it only as duplicate confirm.
- Shape of `patient` in link init is taken as a single object, as the spec's field list shows.
- ABHA/M1 (/api/v1/abha) is still a local mock; real ABHA v3 is out of scope.
