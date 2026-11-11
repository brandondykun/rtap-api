# Accounts, auth and admin: design

Date: 2026-11-11
Scope: `api/` only. No changes to `map/` in this step.

## Intent

rtap is free and fully usable offline with no account. Accounts exist so people can use the cloud features that come later: syncing missions (through PowerSync), joining other people's missions and sharing location. This step builds the account system those features will stand on, and an admin site that lets the sole developer see and fix anything.

It has to be secure without getting in the way of a field app. People may be offline for weeks, and losing a sign-in must never cost them their maps. Local use never depends on the server.

## Goals

- Registration with email and password from the mobile app, plus email confirmation by a 6-digit code typed into the app.
- JWT sign-in with short access tokens and long, rotating refresh tokens that PowerSync can verify later without sharing a secret.
- Two account levels: **unconfirmed** (signed in, with no cloud features) and **confirmed** (cloud features allowed). Enforced on the server by reusable permissions.
- Password reset by an emailed code.
- Account deletion with a 30-day window to restore, then permanent removal.
- A public user ID for finding people to invite, with exact-match lookup.
- A django-unfold admin that is easy to use and powerful: dashboard, search, filters and one-click fixes.
- Every endpoint documented accurately in the OpenAPI schema, since `map/` generates its types from it.

## Non-goals (this step)

- Any change to the mobile app.
- Missions, mission membership and per-mission callsigns. The account only stores a *preferred* callsign.
- Running or configuring the PowerSync service, and sync rules.
- Subscriptions and payments.
- A second admin sign-in step (authenticator codes). Planned for later; nothing here should block it.
- Social sign-in, magic links, Redis, Celery and background workers.

## Anti-goals

- An unconfirmed or scheduled-for-deletion account reaching any cloud feature.
- Revealing whether an email has an account through password reset.
- Letting anyone list or scan users through lookup.
- Storing email codes or refresh tokens in a form that would be usable if the database leaked.
- Hand-rolled API docs or types drifting from the real endpoints.

## Constraints

- Django 6.1, DRF 3.18 and drf-spectacular 0.30 (see `uv.lock`). Check the docs for these versions before using an unfamiliar API.
- Follow `api/AGENTS.md`:
  - uv only;
  - the default permission stays `IsAuthenticated`;
  - every new env var goes in `config/settings.py`, `.env.example`, `docker-compose.yml` and `.do/app.yaml`;
  - migrations are additive first;
  - checks before done: ruff, the format check, the migrations check and pytest.
- Deployed on DigitalOcean App Platform: gunicorn, managed Postgres and a `PRE_DEPLOY` migrate job. There is no Redis and no worker process.
- **Custom user model before the first real migration.** `AUTH_USER_MODEL` must be set in the same change that adds the model. The production database has not been migrated yet, so this step resets the existing migration state:
  - delete the local `db.sqlite3`;
  - recreate the compose `pgdata` volume.
  
  The builder confirms nothing is deployed before relying on this.

## Decisions made with the user

### Account levels
1. **No account:** the app works fully offline. Nothing changes.
2. **Signed in, unconfirmed:**
   - Gets tokens and can use every account endpoint: me (including editing the callsign), change password, confirm, resend code, sign out and delete account.
   - Every cloud endpoint returns `403` with code `email_not_confirmed`.
   - Unconfirmed accounts are kept indefinitely; nothing expires them.
3. **Signed in, confirmed:** cloud features are allowed. A future subscription check is added as another permission at this level.

Confirming the email returns fresh tokens, so the app moves up a level at once.

### Email confirmation and password reset
- Both use **6-digit codes** typed in the app.
- A code lasts **15 minutes**, works **once** and dies after **5 wrong tries**. Requesting a new code cancels the old one.
- Rate limited per email and per IP.
- Forgot password always gives the same response, whether or not the account exists.
- Reset takes the code and a new password together. The new password passes the same validators as registration.
- A reset ends **every** session, signs the user in with fresh tokens, and confirms the email if it wasn't already.

### Sign-in lifetime
- Access token: **15 minutes**.
- Refresh token: **rotates on every use**. The old token stops working, and the session lasts until **180 days pass without a refresh**.
- **Reuse detection:** if a refresh token that was already rotated is used again, that whole session is revoked.
  - *Exception (my call):* on bad signal, the server can rotate the token and the response never arrive, so the app retries with the old token. The previous token is therefore accepted again for **30 seconds** after a rotation, and it gets back the same new pair. The 30 seconds is an env var.
  - Outside that window, or for anything older than the previous token, reuse revokes the session.
  - This keeps people in the field from being signed out by a dropped response.
- Sessions end through sign-out (this device), password reset (all devices), or an admin action (one session or all of them).
- All lifetimes are env vars.

### Account deletion
- In the app, the user re-enters their password to request deletion.
- The account is **scheduled for deletion 30 days out**:
  - all sessions end;
  - a confirmation email gives the final date;
  - the account can't sync or be looked up;
  - it can't be invited.
- **To restore**, the user signs in with their email and password:
  - sign-in returns `403` with code `account_pending_deletion` and the date;
  - the restore endpoint (email and password) clears the flag and returns tokens.
- After 30 days, a daily job **permanently deletes** the account and everything tied to it on the server. The email can then register again.
- A deleted user's **public ID is never reused**.
- *My call:* forgot password and reset also work for a pending account. A successful reset **restores** it, since the code proves they own the email. Forgot still returns the same `204`.
- *My call:* registering with a pending account's email returns `account_pending_deletion`, so the app can offer to sign in and restore. The email is not reused until the account is purged.
- The 30-day window is an env var.

### Public ID and lookup
- Random, assigned at registration and never changed.
- Format: 8 characters from an unambiguous alphabet, shown as `XXXX-XXXX`:
  - uppercase letters and digits;
  - no `0`, `O`, `1`, `I` or `L`.
- Input is normalized: uppercase, the dash is optional, surrounding spaces are ignored.
- `GET` lookup by exact public ID returns **only** the public ID and preferred callsign, never the email.
- Lookup requires a confirmed account and is rate limited. It returns `404` for no match, and for an inactive or scheduled-for-deletion account.

### Preferred callsign
- Optional, not unique, and editable through "me".
- Same rules as the app (`map/src/lib/identity/callsign.ts`): trimmed, uppercased, matching `^[A-Z0-9][A-Z0-9 -]{0,15}$`.
- Uniqueness inside a mission belongs to mission membership later, not here.

### Email
Configured entirely by env vars, with defaults:

| Setting | Local default | Deployed default |
|---|---|---|
| `EMAIL_BACKEND` | console (codes print in the logs) | SMTP |
| `EMAIL_HOST` | | `smtp.gmail.com` |
| `EMAIL_PORT` | | `587` |
| `EMAIL_USE_TLS` | | `true` |
| `EMAIL_HOST_USER` | | |
| `EMAIL_HOST_PASSWORD` | | secret; a Workspace app password |
| `DEFAULT_FROM_EMAIL` | | `rtap <no-reply@…>` |

- Deployed, it points at Google Workspace.
- Postmark, SES or SendGrid can be swapped in by changing these values only.

### Admin
- Uses **django-unfold**. One developer runs it, so it should be friendly and powerful.
- The admin path is an env var (`DJANGO_ADMIN_PATH`, default `admin/`).
- There is no second sign-in step yet.

## How it fits together

### Apps
- A new `accounts` app holds the user model, sessions, email codes, retired public IDs, serializers, views, urls, admin, emails, the purge command and tests.
- `core` gains the shared pieces:
  - permissions;
  - the error format;
  - the base admin class.

### Reading the JWT
The user asked for a middleware. This uses a **DRF authentication class** instead, and the user agreed:
- It reads `Authorization: Bearer <token>` on API requests, verifies it and attaches `request.user`.
- Failures are clean `401`s in the API error format, and the schema shows the bearer auth.
- The admin keeps Django's normal session sign-in. Session authentication is **not** enabled for the API, so CSRF never applies to it.

### Tokens
- Signed with **RS256**:
  - the private key comes from an env var (PEM);
  - each key has a `kid`;
  - an optional second public key can be published during a key change.
- Public keys are served as a **JWKS** at a public, unauthenticated URL (`/api/v1/auth/jwks.json`). PowerSync uses it to verify the same tokens the app sends.
- **Access token claims:**
  - `sub`: the user's UUID;
  - `aud`: env var, so PowerSync's expected audience can be matched;
  - `iss`, `iat`, `exp` and `jti`;
  - `sid`: the session ID;
  - `email_confirmed`: a boolean.
- **Refresh tokens** use their own `aud` (`<JWT_ISSUER>/refresh`), so a service that trusts the JWKS for access tokens (PowerSync) can never accept a refresh token.
- Locally, a key is generated if none is set. Production refuses to start without one, as it does today for `DJANGO_SECRET_KEY`.

### Sessions
A `Session` model (one per sign-in) gives sessions identity, so they can be listed and ended.

**Fields:**
- id, user;
- device label: sent by the app at sign-in, optional;
- created and last-refreshed timestamps;
- a hash of the current refresh token, or a rotation counter;
- revoked-at, plus the reason (sign-out, reset, admin, reuse detected or deletion).

**Behavior:**
- **Refresh:** checks the session is live, rotates the token and updates last-refreshed. A session expires 180 days after its last refresh.
- **Reuse:** a refresh with a token older than the current one revokes the session.
- **Access tokens:** authentication checks that their `sid` session is still live, so ending a session cuts it off immediately, not after 15 minutes.

### Email codes
An `EmailCode` model holds:
- user and purpose (`confirm_email` or `reset_password`);
- an HMAC-SHA256 hash of the code, keyed from the secret key (never the code itself);
- created, expires and used timestamps, and an attempt count.

The confirmation and reset flows share one service for creating, sending and checking codes.

### User model
`AbstractBaseUser` plus `PermissionsMixin`, with these fields:
- UUID primary key, generated by the server;
- `email`: unique, stored lowercased, and the sign-in name;
- `email_confirmed_at`, which can be empty;
- `preferred_callsign`, which can be blank;
- `public_id`: unique and indexed;
- `is_active`, `is_staff`, `date_joined` and `last_login`;
- `deletion_requested_at` and `deletion_due_at`, both of which can be empty.

`RetiredPublicId` holds the public IDs of purged accounts, so they're never issued again.

### Deactivated accounts (my calls)
- Deactivating a user (admin only) **ends all their sessions immediately**.
- **Sign-in:** with the right password, returns `403 account_disabled`. A wrong password still returns `invalid_credentials`.
- **Refresh:** fails with `session_revoked`, since the sessions are already gone.
- **Restore:** refused with `account_disabled`.
- **Forgot password:** still returns `204`, but no email is sent.
- **Lookup:** returns `404`.
- Reactivating doesn't bring old sessions back; the user signs in again.

### Permissions
- `IsAuthenticated` stays the default.
- `IsEmailConfirmed` is added for cloud endpoints. A pending-deletion account has no live sessions, so it can't reach endpoints at all.
- Each endpoint declares its level in one line.

### Error format
All API errors share one shape, through a custom exception handler and documented in the schema:

```json
{"code": "invalid_code", "detail": "That code is not right.", "fields": {...}, "data": {...}}
```

- `fields` appears only for validation errors.
- `data` is optional extra detail for a specific code (my call). For example, `account_pending_deletion` carries `{"deletion_due_at": "<ISO datetime>"}`. Each code's `data` shape is documented in the schema.
- Stable codes include:
  - `invalid_credentials`, `email_not_confirmed`, `account_pending_deletion` and `account_disabled`;
  - `invalid_code`, `code_expired` and `too_many_attempts`;
  - `token_invalid`, `session_revoked` and `throttled`.

### Rate limiting
- DRF scoped throttles on register, sign-in, refresh, confirm, resend, forgot, reset, restore and lookup.
- They use Django's **database cache**, because there is no Redis and the gunicorn workers must share counts. The `createcachetable` command is added to the pre-deploy job.
- **The cache is set by an env var** (`CACHE_URL`), which defaults to the database cache. Redis will arrive with Django Channels for live location; moving throttling and caching onto it then must be a config change only, with no code change. The user decided Redis waits until then.
- Resend limits per email (for example a 60-second cooldown and a cap per hour) come from the code records themselves.

### Endpoints (under `/api/v1/`)

| Method & path | Who | Does |
|---|---|---|
| `POST auth/register/` | anyone | email, password, optional callsign → user and tokens; sends a confirmation code |
| `POST auth/login/` | anyone | email, password, optional device label → user and tokens |
| `POST auth/refresh/` | anyone with a refresh token | → new access and refresh tokens |
| `POST auth/logout/` | signed in | ends this session |
| `POST auth/confirm-email/` | signed in | code → user and fresh tokens |
| `POST auth/confirm-email/resend/` | signed in, unconfirmed | sends a new code |
| `POST auth/password/forgot/` | anyone | email → always `204` |
| `POST auth/password/reset/` | anyone | email, code, new password → user and tokens |
| `POST auth/restore/` | anyone | email, password for a pending account → user and tokens |
| `GET auth/jwks.json` | anyone | public keys |
| `GET/PATCH me/` | signed in | view the account; edit the callsign |
| `POST me/change-password/` | signed in | current and new password; ends other sessions |
| `POST me/delete/` | signed in | password → scheduled for deletion |
| `GET users/lookup/<public_id>/` | confirmed | public ID and callsign |

- Registering an email that already exists returns a clear "already registered" error. Sign-up has to tell people this; it is rate limited.
- Login with the wrong email or password returns one `invalid_credentials` error either way.
- The user payload contains the id, email, `email_confirmed`, public ID, callsign and `date_joined`. The token response contains the access token, the refresh token, and the expiry time of each.

### Purge job
- The management command `purge_deleted_accounts` deletes accounts whose `deletion_due_at` has passed. For each one it records the retired public ID and logs a count.
- It runs daily. The builder confirms App Platform's current scheduled-job support and adds it to `.do/app.yaml`, or uses the simplest alternative if that falls short.

### Admin (django-unfold)
- **Shared base admin class in `core`:**
  - unfold styling;
  - IDs and timestamps read-only;
  - consistent search and list defaults.
  
  Every future model uses it.
- **Dashboard:**
  - user totals: confirmed, unconfirmed and scheduled for deletion;
  - sign-ups over the last 7 and 30 days;
  - recent sign-ups;
  - accounts scheduled for deletion, with their dates.
- **Users:**
  - **Search:** email, public ID and callsign.
  - **Filters:** confirmed, active, scheduled for deletion, staff and join date.
  - **Columns:** email, public ID, callsign, a confirmed badge, last sign-in and joined date.
  - **Detail tabs:** Account, Security (sessions and password), Codes, and Deletion.
  - **Actions,** on the detail page and in bulk where it makes sense:
    - confirm email by hand;
    - resend the confirmation code;
    - send a password reset code;
    - end all sessions;
    - deactivate or reactivate;
    - restore from deletion;
    - delete now, behind a confirmation step.
  - **Superusers:** create and change superusers works through email.
- **Sessions:** list and detail, with a filter for live sessions, and an action to end one or many.
- **Email codes:** read-only. Shows purpose, sent time, attempts and used state, never the code.
- **Change history:** Django's admin log is shown read-only and filterable, and every custom admin action writes to it.
- **Sign-in:** the admin uses email and password. You get access through `createsuperuser`.

## Left to the builder

- Library choices within the decisions above. The expectation is `djangorestframework-simplejwt` for signing and verification plus its RS256 support, with session tracking as described, and `django-unfold`. The builder may hand-roll the token layer if simplejwt makes session rotation awkward.
- Email templates (plain text plus simple HTML) and their wording.
- Exact throttle rates and resend caps.
- Module layout inside `accounts/`, service versus view split, and test structure. All flows need tests, including:
  - expiry, attempt limits and reuse detection;
  - deletion and restore;
  - the purge job;
  - lookup privacy;
  - the permission levels;
  - the schema.
- Exact names of the new env vars, following the existing `DJANGO_` / plain naming.
- Updating `api/AGENTS.md` and the README for the new env vars, key generation and the purge job.
