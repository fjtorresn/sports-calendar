# 0006 — In-house authentication: Argon2id passwords, JWT access tokens, rotating refresh tokens

- **Status:** Accepted
- **Date:** 2026-11-03

## Context

Phase 4 adds sign-up and login (FR-1) so preferences can be managed through the API
instead of the CLI. design.md §5.4 left open whether to build authentication or use an
external provider (Auth0, Clerk, Supabase Auth, Firebase Auth).

Constraints: a learning project (understanding the mechanism matters), a free tier with
no vendor lock-in, clients that are a web app, a future mobile app and Swagger's `/docs`,
and NFR-7 (hashed passwords, secrets only in the environment).

## Decision

**Build it in-house on vetted libraries**; never implement the cryptography ourselves.

- **Passwords:** Argon2id via `pwdlib` (recommended by FastAPI's docs; `passlib` is
  unmaintained). Hashes are upgraded on login when the parameters change. Length 10–128.
- **Access token:** a JWT (HS256, `PyJWT`) valid for **15 minutes**, with claims `sub`
  (user id), `type=access`, `iat` and `exp`. Sent as `Authorization: Bearer`. The algorithm
  is pinned when decoding (blocks `alg: none` and algorithm confusion). `JWT_SECRET` is
  required and has no default.
- **Refresh token:** an opaque random string (`secrets.token_urlsafe(32)`) valid for
  **30 days**, used only at `POST /auth/refresh`. Stored as a SHA-256 hash in
  `refresh_tokens`, grouped by `family_id` (one family per login).
  - **Rotation:** every refresh marks the token as used (`used_at`) and issues a new one.
  - **Reuse detection:** presenting a used token revokes the whole family: someone holds a
    copy, and we can't tell whether it's the user or a thief.
  - **Logout** revokes the family. A daily task purges tokens that can no longer be used.
- **Login** follows the OAuth2 password form (`POST /auth/token`), so Swagger's
  **Authorize** button works. Unknown email, wrong password and missing password return
  the **same 401**, and a dummy hash keeps the timing similar.
- **Brute force:** 5 failed logins per email + IP within 15 minutes → 429, counted in Redis.
- **Authorization:** user-scoped resources live under `/me`. The user comes from the token,
  never from an id in the URL, so one user can't reach another's data by changing a number
  (BOLA/IDOR, OWASP API Security #1). Other users' resources answer 404, not 403.

## Alternatives considered

- **External provider (Auth0, Clerk…):** less code and features like MFA and social login
  for free, but it hides the mechanism this project wants to teach, ties us to a vendor,
  and adds a network dependency to every login. Worth revisiting if social login or MFA
  becomes a requirement.
- **Server-side sessions only (cookie + session table):** simple and revocable, but needs a
  database or Redis lookup on every request and fits mobile clients worse. The refresh
  table gives us the same revocability where it matters.
- **Long-lived JWT without refresh tokens:** simplest, but a leaked token works for weeks
  and can't be revoked.

## Consequences

- ✅ Short damage window for a stolen access token (15 min); sessions stay revocable.
- ✅ Same mechanism for web, mobile and Swagger.
- ⚠️ Access tokens can't be revoked before they expire (deactivating a user does block
  them, since `get_current_user` loads the user).
- ⚠️ Two clients refreshing the same token concurrently look like reuse and end the
  session. Rows are locked (`FOR UPDATE`) so only one wins; a grace period is the fix if
  this shows up in practice.
- ⚠️ Registering with a taken email returns 409, which reveals that the email exists.
  Acceptable without email verification; revisit together with it.
- ⚠️ The per-IP limit needs the real client IP: behind a proxy, uvicorn must trust its
  headers (`--proxy-headers`), to be set up in the deployment phase.
- 🔜 Phase 5 decides how the browser stores tokens (httpOnly cookie vs memory).
- 🔜 Not yet: email verification, password reset, MFA.
