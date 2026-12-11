# Working rules for AI agents in this repo

Standing rules from Aditya (the repo owner) for any AI agent that touches this codebase: Gemini, z.ai, Antigravity, Instinct, or any other. They exist because this is an ABDM integration heading for real certification: wrong code that looks right is the main risk.

## 1. How code gets written

- The agent works directly as the sole implementer and verifier in this repository (the earlier two-agent split rule is retired).
- The agent may execute multiple roadmap days continuously end-to-end, verifying and committing each milestone cleanly (the earlier one-day-at-a-time pause limit is retired).
- Before any ABDM-facing work, read the current live docs at https://docs.abdm.gov.in/ first. The v3 endpoints in this repo were verified against them on Dec 6, 2026; ABDM changes its specs.

## 2. Secrets

- Never commit `.env` or any real credential. `.env` is gitignored; keep it that way.
- The sandbox `SBX_` client ID and secret live only in the user's local `.env`. Never paste them into a chat, a prompt, a file or a commit. `.env.example` carries placeholders only.

## 3. Verification standard (required for every delivered change)

- Run the full test suite: `pytest` must stay green (445 passed, 1 skipped), along with `ruff check .` and `mypy app`.
- Prove the change with a real app run, not just imports.
- Exercise failure cases, not only the happy path.
- List explicitly what was NOT verified (for example Postgres, the live ABDM sandbox, Windows/Python 3.12).
- Report verification errors immediately. Do not patch around them silently.

## 4. Delivery & Git Commits

- The agent edits files directly, runs full verification, and commits locally using conventional commit messages (no patch/`.txt` delivery required).
- Always commit using the repo-local git identity matching the existing commit history (`user.name = Addy0312`, `user.email = hagurikante@gmail.com`) configured via `git config --local` for this repository folder only — never use the system default identity and never modify global git config.
- Do not push to remote unless the user explicitly asks.

## 5. Technical facts that are easy to get wrong

- ABDM/Fidelius encryption uses Weierstrass Curve25519 (65-byte uncompressed public key `0x04 || x || y`), not RFC 7748 X25519. The ECDH core landed on Day 19; HKDF/AES-GCM is Day 20 work.
- Idempotency is a design pillar: header `x-idempotency-key` on the internal API, REQUEST-ID on ABDM callbacks. Day 15 decision: identical replays are accepted; a changed body under the same key returns 409.
- `ABDM_BASE_URL` must not include the `/gateway` suffix; config strips it.
- Known open issues (full list in [docs/HANDOVER.md](docs/HANDOVER.md) section 8) include: no inbound ABDM JWT or consent-signature verification, ABHA M1 still a mock, OTP SMS stub, imaging media gap, no Postgres verification, no live sandbox run beyond the session call. Treat these as tracked open work, not as dead code to remove.
