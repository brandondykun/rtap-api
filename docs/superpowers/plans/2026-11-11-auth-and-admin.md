# Accounts, Auth and Admin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Email/password accounts with code confirmation, rotating JWT sessions PowerSync can verify, password reset, 30-day recoverable deletion, public-ID lookup, and a django-unfold admin hub.

**Architecture:** A new `accounts` app owns the user model, sessions, email codes and every auth endpoint, with logic in small service modules and thin views. `core` gains the shared error format, permissions, schema helpers and base admin. Tokens are RS256 JWTs made with PyJWT (hand-rolled, as the spec allows, because sessions with rotation, a grace window and reuse detection don't fit simplejwt's model). A DRF authentication class reads them and checks the session is still live.

**Tech Stack:** Django 6.1, DRF 3.18, drf-spectacular 0.30, PyJWT[crypto], django-unfold, pytest-django, uv.

**Spec:** `docs/superpowers/specs/2026-11-11-auth-and-admin-design.md`

## Global Constraints

- uv only (`uv add`, `uv run`). Check the docs for the installed versions before using an unfamiliar API: Django 6.1, DRF 3.18, drf-spectacular 0.30, unfold (from `uv.lock` after install).
- Every task ends green on: `uv run ruff check .`, `uv run ruff format --check .`, `uv run python manage.py makemigrations --check --dry-run`, `uv run pytest`. The last task also runs `uv run python manage.py spectacular --file /tmp/schema.yml --validate --fail-on-warn`.
- Default permission stays `IsAuthenticated`. Open endpoints use an explicit `AllowAny`.
- **Env vars:** every new one goes in `config/settings.py`, `.env.example`, `docker-compose.yml` and `.do/app.yaml`. The full list is in Task 9; earlier tasks add theirs to `settings.py` and `.env.example`, and Task 9 completes compose and App Platform.
- **Fixed values from the spec:**
  - access token: 15 min;
  - refresh session: 180 days since the last refresh;
  - refresh grace window: 30 s;
  - code: 6 digits, valid 15 min, single use, 5 wrong tries;
  - deletion window: 30 days.
  
  The lifetimes and windows are env vars, with those values as defaults.
- **Public ID:** 8 characters from `23456789ABCDEFGHJKMNPQRSTUVWXYZ`, stored and shown as `XXXX-XXXX`. It is never reused.
- **Callsign:** trimmed, uppercased, matching `^[A-Z0-9][A-Z0-9 -]{0,15}$`, or blank.
- **Error shape:** `{"code", "detail", "fields"?, "data"?}`. Stable codes, each with its HTTP status:

  | Code | Status |
  |---|---|
  | `invalid` (validation) | 400 |
  | `invalid_credentials` | 401 |
  | `token_invalid` | 401 |
  | `session_revoked` | 401 |
  | `not_authenticated` | 401 |
  | `email_not_confirmed` | 403 |
  | `account_pending_deletion` | 403, `data.deletion_due_at` |
  | `account_disabled` | 403 |
  | `invalid_code` | 400 |
  | `code_expired` | 400 |
  | `too_many_attempts` | 400 |
  | `email_taken` | 400 |
  | `already_confirmed` | 400 |
  | `not_pending_deletion` | 400 |
  | `not_found` | 404 |
  | `throttled` | 429, `data.retry_after` |

- **Commits:** Conventional Commits, one per task, in `api/` only, and **no `Co-Authored-By` or other trailers**.

## Review Focus

1. **Email with different case or spaces:** registering ` Bob@X.com ` and signing in as `bob@x.com` reaches the same account. Registering `BOB@x.com` again gives `email_taken`. (Test in Task 5.)
2. **Malformed or foreign tokens:** a missing `Bearer` prefix, garbage, an expired access token, a refresh token used as an access token, a wrong `aud`, or a token signed with an unknown key all return `401 token_invalid`, never a 500. A token signed with the *previous* key still verifies. (Test in Task 4.)
3. **Refresh edge cases:** a retry within 30 s returns a working pair. Reuse after 30 s revokes the session, and the newest token then also fails. A session idle for more than 180 days fails with `session_revoked`. (Test in Task 4.)
4. **Lookup input variants:** `k7qm4xrt`, ` K7QM-4XRT `, `K7QM4XRT` all match. Ambiguous characters, a wrong length or 50 characters of junk give `404 not_found`, never a 500. The response never contains the email. (Test in Task 7.)
5. **Reset for unknown, disabled or pending accounts:** unknown or disabled gives `204` and sends no email. Pending gives `204`, sends an email, and a successful reset restores the account. A valid code for user A can't reset user B. (Test in Task 6.)

---

### Task 1: Custom user model, public ID and callsign rules

**Files:**
- Create: `accounts/` (via `startapp`): `apps.py`, `models.py`, `managers.py`, `identity.py`, `migrations/0001_initial.py`, `tests/__init__.py`, `tests/test_identity.py`, `tests/test_models.py`
- Create: root `conftest.py`
- Modify: `config/settings.py` (`INSTALLED_APPS`, `AUTH_USER_MODEL`), `pyproject.toml` (dependencies)

**Interfaces:**
- Produces:
  - `accounts.identity`:
    - `PUBLIC_ID_ALPHABET: str`
    - `generate_public_id() -> str` (format `XXXX-XXXX`)
    - `normalize_public_id(raw: str) -> str | None` (`None` if it can't be valid)
    - `normalize_callsign(raw: str) -> str` (raises `django.core.exceptions.ValidationError` with code `invalid_callsign`)
  - `accounts.models.User`:
    - fields: `id` UUID pk, `email` unique, `email_confirmed_at`, `preferred_callsign`, `public_id` unique, `is_active`, `is_staff`, `date_joined`, `last_login`, `deletion_requested_at`, `deletion_due_at`
    - properties: `email_confirmed: bool`, `pending_deletion: bool`
  - `accounts.models.RetiredPublicId(public_id unique, retired_at)`
  - `UserManager`: `create_user(email, password=None, **extra)` and `create_superuser(email, password, **extra)`. Both lowercase and strip the email; `create_superuser` sets `email_confirmed_at`.
  - `conftest.py` fixtures:
    - `user` (confirmed, password `"correct horse 42"`)
    - `unconfirmed_user`
    - `api_client` (a DRF `APIClient`)

  Task 4 adds `auth_client`.

- [ ] **Step 1: Add dependencies and reset local databases**

```bash
uv add "pyjwt[crypto]" django-unfold
rm -f db.sqlite3
docker compose down -v   # local dev data only; the spec approves this one-time reset
```

- [ ] **Step 2: Create the app.** Run `uv run python manage.py startapp accounts`, delete `accounts/tests.py`, and add `accounts/tests/__init__.py`. Add `"accounts"` to the `# Local` block, and set `AUTH_USER_MODEL = "accounts.User"`.

- [ ] **Step 3: Write failing tests** in `accounts/tests/test_identity.py` and `test_models.py`:

```python
def test_generated_public_id_shape():
    pid = generate_public_id()
    assert re.fullmatch(r"[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{4}-[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{4}", pid)

@pytest.mark.parametrize("raw", ["k7qm4xrt", " K7QM-4XRT ", "K7QM4XRT", "k7qm-4xrt"])
def test_normalize_public_id_variants(raw):
    assert normalize_public_id(raw) == "K7QM-4XRT"

@pytest.mark.parametrize("raw", ["", "K7QM-4XR", "K7QM-4XRTT", "O0I1-L000", "x" * 50, "K7QM_4XRT"])
def test_normalize_public_id_rejects(raw):
    assert normalize_public_id(raw) is None

@pytest.mark.parametrize("raw,expected", [(" alpha 1 ", "ALPHA 1"), ("", ""), ("bravo-2", "BRAVO-2")])
def test_normalize_callsign(raw, expected):
    assert normalize_callsign(raw) == expected

@pytest.mark.parametrize("raw", ["-ALPHA", "A" * 17, "ALPHA!"])
def test_normalize_callsign_rejects(raw):
    with pytest.raises(ValidationError):
        normalize_callsign(raw)

def test_create_user_normalizes_email_and_assigns_public_id(db):
    u = User.objects.create_user(" Bob@X.com ", "pw-123456789")
    assert u.email == "bob@x.com" and normalize_public_id(u.public_id) == u.public_id
    assert not u.email_confirmed and not u.pending_deletion

def test_public_id_skips_retired_ids(db, monkeypatch): ...
    # Make the generator yield a retired id, then a fresh one; the user gets the fresh one.

def test_create_superuser_is_confirmed_staff(db):
    u = User.objects.create_superuser("admin@x.com", "pw-123456789")
    assert u.is_staff and u.is_superuser and u.email_confirmed
```

- [ ] **Step 4: Run them and confirm they fail.** Run `uv run pytest accounts/`. Expected: import errors.

- [ ] **Step 5: Implement `identity.py`, `managers.py` and `models.py`.**
  - `generate_public_id` uses `secrets.choice`.
  - `User.save` assigns `public_id` when it's empty. It retries until the ID isn't in `User` or `RetiredPublicId`.
  - `USERNAME_FIELD = "email"`, `REQUIRED_FIELDS = []`.
  - `email` is an `EmailField(unique=True)`. The manager lowercases the email. `clean()` lowercases it too, so admin forms behave the same.
  - `preferred_callsign = CharField(max_length=16, blank=True)`.
  - `public_id = CharField(max_length=9, unique=True, editable=False)`.
  - `Meta.ordering = ["-date_joined"]`.
  - Create the migration with `uv run python manage.py makemigrations accounts`.

- [ ] **Step 6: Add the shared fixtures to `conftest.py`.** Include an autouse fixture that clears the cache: `django.core.cache.cache.clear()`.

- [ ] **Step 7: Run the tests and the full check list.** All of it passes, and `test_health` still passes.

- [ ] **Step 8: Commit.** `feat(accounts): add custom user model with public id and callsign rules`

---

### Task 2: Shared error format, permissions, cache and throttles

**Files:**
- Create: `core/exceptions.py`, `core/permissions.py`, `core/schema.py`, `core/tests/test_errors.py`
- Modify: `config/settings.py`, `pyproject.toml` (pytest env), `.env.example`

**Interfaces:**
- Produces:
  - `core.exceptions`:
    - `ApiError(APIException)`: `__init__(self, code: str, detail: str, status_code: int, data: dict | None = None)`
    - `api_exception_handler(exc, context)`
  - `core.schema`:
    - `ErrorSerializer`: component `Error`, fields `code`, `detail`, optional `fields` (dict), optional `data` (dict)
    - `error_responses(*statuses: int) -> dict[int, type[ErrorSerializer]]`, to use inside `@extend_schema(responses={...})`
  - `core.permissions.IsEmailConfirmed`: denies with code `email_not_confirmed`, status 403.
  - Settings:
    - `CACHES` from `CACHE_URL`;
    - `REST_FRAMEWORK["EXCEPTION_HANDLER"]`;
    - `DEFAULT_THROTTLE_RATES` scopes `auth_login`, `auth_register`, `auth_code`, `auth_refresh`, `user_lookup`.

- [ ] **Step 1: Write failing tests** in `core/tests/test_errors.py`. Use throwaway views wired through `urlpatterns` with `pytest.mark.urls`, or the handler called directly:

```python
def test_validation_error_shape():
    resp = handler(ValidationError({"email": ["bad"]}))
    assert resp.status_code == 400 and resp.data == {"code": "invalid", "detail": ANY, "fields": {"email": ["bad"]}}

def test_api_error_with_data():
    resp = handler(ApiError("account_pending_deletion", "Scheduled.", 403, {"deletion_due_at": "2026-12-11T00:00:00Z"}))
    assert resp.data == {"code": "account_pending_deletion", "detail": "Scheduled.", "data": {"deletion_due_at": "2026-12-11T00:00:00Z"}}

def test_not_authenticated_shape():
    assert handler(NotAuthenticated()).data["code"] == "not_authenticated"

def test_throttled_has_retry_after():
    resp = handler(Throttled(wait=12))
    assert resp.status_code == 429 and resp.data["code"] == "throttled" and resp.data["data"] == {"retry_after": 12}

def test_is_email_confirmed(rf, user, unconfirmed_user):
    # has_permission is True for user; for unconfirmed_user it is False and .code == "email_not_confirmed"
```

- [ ] **Step 2: Run them and confirm they fail.**

- [ ] **Step 3: Implement the error format.**
  - **Handler:**
    - call DRF's default handler first;
    - map `ValidationError` to `invalid` plus `fields`;
    - other DRF exceptions use their code from `exc.get_codes()` (a string) or `default_code`;
    - `ApiError` adds `data`;
    - `Throttled` adds `data.retry_after`, using `math.ceil(exc.wait)`.
  - **Permission:** set `code = "email_not_confirmed"` and `message`. Raise `PermissionDenied(detail=..., code=...)` from `has_permission`, so the code survives.
  - **Settings:**
    - `CACHE_URL` parsing: unset gives `DatabaseCache` with table `rtap_cache`; `locmem://` gives `LocMemCache`; `redis://…` or `rediss://…` gives `django.core.cache.backends.redis.RedisCache` with that location.
    - Throttle rates: `auth_login 10/min`, `auth_register 10/hour`, `auth_code 10/min`, `auth_refresh 60/min`, `user_lookup 30/min`.
    - Add `CACHE_URL=locmem://` to the pytest env.

- [ ] **Step 4: Run the tests and the full check list.**

- [ ] **Step 5: Commit.** `feat(core): add shared error format, email-confirmed permission and cache config`

---

### Task 3: Email sending and email codes

**Files:**
- Create: `accounts/models.py` (add `EmailCode`), `accounts/codes.py`, `accounts/emails.py`, `accounts/templates/accounts/email/{confirm_email,reset_password,deletion_scheduled}.{txt,html}`, `accounts/tests/test_codes.py`, migration
- Modify: `config/settings.py` (email settings), `.env.example`

**Interfaces:**
- Produces:
  - `EmailCode`:
    - `id` UUID, `user` FK (CASCADE, `related_name="email_codes"`)
    - `purpose` choices `confirm_email` / `reset_password`
    - `code_hash`, `created_at`, `expires_at`, `attempts`, `used_at`
  - `accounts.codes`:
    - `issue_code(user, purpose) -> str`: cancels unused codes for that purpose, creates a new one, returns the plain code.
    - `verify_code(user, purpose, code: str) -> None`: raises `ApiError` with `invalid_code`, `code_expired` or `too_many_attempts`, and marks the code used on success.
    - `can_send(user, purpose) -> int`: 0 means OK, otherwise the seconds to wait. The cooldown is 60 s since the last code, with at most 5 per rolling hour.
  - `accounts.emails`:
    - `send_confirm_email(user, code)`
    - `send_reset_password(user, code)`
    - `send_deletion_scheduled(user)`

- [ ] **Step 1: Write failing tests.** Use `mailoutbox` from pytest-django, and freeze time by monkeypatching `django.utils.timezone.now` in `accounts.codes`.

```python
def test_issue_and_verify(user):
    code = issue_code(user, "confirm_email")
    assert re.fullmatch(r"\d{6}", code)
    verify_code(user, "confirm_email", code)
    assert EmailCode.objects.get().used_at is not None

def test_code_is_stored_hashed(user):
    code = issue_code(user, "confirm_email")
    assert code not in EmailCode.objects.get().code_hash

def test_code_single_use(user)            # second verify -> invalid_code
def test_code_expires_after_15_minutes(user)  # now+15m+1s -> code_expired
def test_fifth_wrong_try_locks(user)      # 4 wrong -> invalid_code each; 5th wrong -> too_many_attempts; then the right code -> too_many_attempts
def test_new_code_cancels_old(user)       # old code -> invalid_code, new code works
def test_purpose_is_separate(user)        # confirm code fails for reset_password
def test_can_send_cooldown_and_hourly_cap(user)  # 0, then >0 within 60 s; after 5 codes in an hour -> >0
def test_confirm_email_sent(user, mailoutbox)  # subject mentions confirm, body has the code, to == [user.email]
```

- [ ] **Step 2: Run them and confirm they fail.**

- [ ] **Step 3: Implement it.**
  - The code comes from `f"{secrets.randbelow(10**6):06d}"`.
  - The hash is `salted_hmac("accounts.email-code", f"{purpose}:{user.pk}:{code}").hexdigest()`, compared with `constant_time_compare`.
  - Only the newest unused, uncancelled code counts. Cancelling sets `used_at`.
  - Emails are sent with `EmailMultiAlternatives`, rendering the txt and html templates.
  - **Email settings (spec table):**
    - `EMAIL_BACKEND` defaults to console when `DEBUG`, otherwise `django.core.mail.backends.smtp.EmailBackend`;
    - `EMAIL_HOST=smtp.gmail.com`, `EMAIL_PORT=587`, `EMAIL_USE_TLS=true`;
    - `EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD` default to empty;
    - `DEFAULT_FROM_EMAIL=rtap <no-reply@example.com>`.

- [ ] **Step 4: Run the tests and the full check list.**

- [ ] **Step 5: Commit.** `feat(accounts): add email codes and transactional emails`

---

### Task 4: Signing keys, sessions, tokens and bearer authentication

**Files:**
- Create:
  - `accounts/keys.py`, `accounts/tokens.py`, `accounts/sessions.py`, `accounts/authentication.py`
  - `accounts/schema.py` (drf-spectacular auth extension)
  - `accounts/models.py` (add `Session`), migration
  - `accounts/tests/test_tokens.py`, `accounts/tests/test_authentication.py`
- Modify:
  - `config/settings.py` (JWT and auth settings, `DEFAULT_AUTHENTICATION_CLASSES`)
  - `.gitignore`, `.dockerignore` (`.jwt-dev-key.pem`)
  - `pyproject.toml` (pytest env `JWT_ALLOW_DEV_KEY=true`), `.env.example`, `conftest.py`

**Interfaces:**
- Produces:
  - **Settings:**
    - `JWT_PRIVATE_KEY` (PEM; literal `\n` sequences are allowed and converted)
    - `JWT_KEY_ID="rtap-1"`
    - `JWT_PREVIOUS_PUBLIC_KEY` and `JWT_PREVIOUS_KEY_ID`, both optional
    - `JWT_AUDIENCE="rtap"`, `JWT_ISSUER="rtap-api"`
    - `JWT_ALLOW_DEV_KEY` (default `DEBUG`)
    - `AUTH_ACCESS_TOKEN_MINUTES=15`, `AUTH_REFRESH_INACTIVITY_DAYS=180`, `AUTH_REFRESH_GRACE_SECONDS=30`
    
    When there is no key and `JWT_ALLOW_DEV_KEY` is off, settings raise `RuntimeError`. When there is no key and it's on, `keys.py` creates and reuses `BASE_DIR/.jwt-dev-key.pem`.
  - `accounts.keys`:
    - `signing_key() -> (kid, private_key)`
    - `verification_keys() -> dict[kid, public_key]`
    - `jwks() -> dict` (`{"keys": [...]}`, each with `kid`, `alg: RS256` and `use: sig`)
  - `Session`:
    - `id` UUID, `user` FK (`related_name="sessions"`), `device_label` (max 100, blank)
    - `created_at`, `last_refreshed_at`, `generation` int, `rotated_at` (null)
    - `revoked_at` (null) and `revoke_reason` (choices `sign_out`, `password_reset`, `password_change`, `admin`, `reuse_detected`, `deletion`, `deactivated`)
    - `is_live` property
  - `accounts.sessions`:
    - `start_session(user, device_label="") -> TokenPair`
    - `refresh(refresh_token: str) -> TokenPair`
    - `reissue(session) -> TokenPair` (rotates; used after confirming the email)
    - `revoke(session, reason)`
    - `revoke_all(user, reason, except_session=None)`
  - `accounts.tokens`:
    - `TokenPair` dataclass: `access`, `refresh`, `access_expires_at`, `refresh_expires_at`, `session`
    - `encode_access(user, session) -> (str, datetime)`
    - `encode_refresh(session) -> (str, datetime)`
    - `decode(token, typ: Literal["access", "refresh"]) -> dict`: raises `ApiError("token_invalid", ..., 401)`
  - **Claims:**
    - access: `sub` (str(user.id)), `sid`, `email_confirmed`, `typ="access"`, `aud`, `iss`, `iat`, `exp`, `jti`
    - refresh: `sub`, `sid`, `gen`, `typ="refresh"`, `aud`, `iss`, `iat`, `exp`, `jti`
    - header: `kid`
  - `accounts.authentication.BearerAuthentication`:
    - returns `(user, claims)` and sets `request.session_obj`;
    - with no header, returns `None`;
    - a bad token gives `token_invalid`; a dead session or inactive/pending user gives `session_revoked`.
  - `conftest.auth_client(user)` gives an `APIClient` with a bearer token from `start_session`.

- [ ] **Step 1: Write failing tests.**

```python
def test_access_token_claims(user):
    pair = start_session(user, "iPhone")
    claims = jwt.decode(pair.access, options={"verify_signature": False})
    assert claims["sub"] == str(user.id) and claims["sid"] == str(pair.session.id)
    assert claims["email_confirmed"] is True and claims["typ"] == "access" and claims["aud"] == "rtap"
    assert pair.access_expires_at - timezone.now() <= timedelta(minutes=15)

def test_jwks_verifies_tokens(user)       # build a key from jwks()["keys"][0] via jwt.PyJWK; decode the access token with it
def test_previous_key_still_verifies(user, settings)  # sign with key A, then make A "previous" and B current -> decode works
@pytest.mark.parametrize("bad", ["", "garbage", "Bearer", "Bearer x.y.z", "Token abc"])
def test_malformed_header_is_401(api_client, user, bad)  # GET a protected test route -> 401 token_invalid (or not_authenticated when the header is empty)
def test_refresh_token_rejected_as_access(api_client, user)  # 401 token_invalid
def test_wrong_audience_rejected(user, settings)   # token_invalid
def test_expired_access_rejected(user)             # time travel 16 min -> 401 token_invalid
def test_refresh_rotates(user)                     # new refresh works; generation +1
def test_refresh_retry_within_grace(user)          # refresh(old) twice within 30 s -> both return working pairs; session live
def test_reuse_after_grace_revokes(user)           # refresh(old) after 31 s -> session_revoked; newest refresh also fails; reason reuse_detected
def test_older_generation_revokes(user)            # two rotations, then the first token -> revoked
def test_idle_180_days_expires(user)               # time travel 180 d + 1 s -> session_revoked
def test_revoked_session_cuts_access_immediately(api_client, user)  # revoke -> next request with the still-unexpired access token -> 401 session_revoked
def test_inactive_user_rejected(api_client, user)  # 401 session_revoked
```

The protected test route can be `reverse("me")` once Task 6 exists. Until then, use a throwaway view under `pytest.mark.urls`.

- [ ] **Step 2: Run them and confirm they fail.**

- [ ] **Step 3: Implement it.**
  - `jwt.encode(..., algorithm="RS256", headers={"kid": kid})`.
  - Decode picks the key by the header `kid`, with `algorithms=["RS256"]`, `audience=JWT_AUDIENCE`, `issuer=JWT_ISSUER`, `options={"require": ["exp", "iat", "sub", "sid", "typ"]}`. Every PyJWT error becomes `token_invalid`.
  - **`refresh`** works inside `transaction.atomic()` with `select_for_update` on the session:

    ```
    if not session.is_live or now - session.last_refreshed_at > inactivity: raise session_revoked
    if gen == session.generation: session.generation += 1; session.rotated_at = now; session.last_refreshed_at = now; issue(gen=session.generation)
    elif gen == session.generation - 1 and now - session.rotated_at <= grace: issue(gen=session.generation)   # same generation, no bump
    else: revoke(session, "reuse_detected"); raise session_revoked
    ```

  - Refresh `exp = last_refreshed_at + inactivity`.
  - `start_session` calls `django.contrib.auth.models.update_last_login`.
  - Register an `OpenApiAuthenticationExtension` for `BearerAuthentication` with an http bearer JWT scheme. Import `accounts.schema` in `AccountsConfig.ready()`.
  - Set `DEFAULT_AUTHENTICATION_CLASSES = ["accounts.authentication.BearerAuthentication"]`. API session auth is off; the admin still uses Django sessions through middleware.

- [ ] **Step 4: Run the tests and the full check list.**

- [ ] **Step 5: Commit.** `feat(accounts): add RS256 tokens, rotating sessions and bearer auth`

---

### Task 5: Register, sign in, refresh, sign out, confirm email, JWKS

**Files:**
- Create: `accounts/auth.py`, `accounts/serializers.py`, `accounts/views/auth.py` (make `views` a package), `accounts/urls.py`, `accounts/tests/test_register_login.py`, `accounts/tests/test_confirm.py`
- Modify: `config/urls.py` (include `accounts.urls` under `api/v1/`)

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces:
  - **Serializers** (component names in brackets):
    - `UserSerializer` [`User`]: `id`, `email`, `email_confirmed`, `public_id`, `preferred_callsign` (writable), `date_joined`
    - `TokenPairSerializer` [`TokenPair`]: `access`, `refresh`, `access_expires_at`, `refresh_expires_at`
    - `AuthResponseSerializer` [`AuthResponse`]: `user`, `tokens`
    - `RegisterSerializer`: `email`, `password` (write-only), `preferred_callsign` optional, `device_label` optional
    - `LoginSerializer`: `email`, `password`, `device_label` optional
    - `RefreshSerializer`: `refresh`
    - `CodeSerializer`: `code`
  - Helper `auth_response(user, pair) -> dict`.
  - **Route names:** `auth-register`, `auth-login`, `auth-refresh`, `auth-logout`, `auth-confirm-email`, `auth-confirm-email-resend`, `auth-jwks`. The paths are exactly the spec's table.
  - `accounts.auth.check_credentials(email, password) -> User`: raises `invalid_credentials`, `account_disabled` or `account_pending_deletion` (with `data.deletion_due_at`). It always runs the password hasher, even when the user is missing (check against a cached `make_password` dummy), so timing doesn't leak whether an account exists.

- [ ] **Step 1: Write failing tests** (with response bodies):
  - **Register:**
    - returns 201 with `AuthResponse`, `email_confirmed` false and a public ID;
    - sends one confirmation email;
    - the stored email is lowercased.
  - **Register conflicts:**
    - a duplicate in another case gives 400 `email_taken`;
    - a pending account's email gives 403 `account_pending_deletion` with `data.deletion_due_at`.
  - **Register validation:**
    - a weak password gives 400 `invalid` with `fields.password`;
    - a bad callsign gives `fields.preferred_callsign`.
  - **Login:**
    - ` BOB@X.COM ` with the right password returns 200 with `AuthResponse`, and `last_login` is set;
    - a wrong password and an unknown email both give 401 `invalid_credentials` with identical bodies;
    - an inactive user with the right password gives 403 `account_disabled`;
    - a pending user gives 403 `account_pending_deletion` with the date.
  - **Refresh and sign-out:**
    - refresh returns 200 with a `TokenPair`, and garbage gives 401 `token_invalid`;
    - sign-out returns 204, and the session is revoked with reason `sign_out`;
    - sign-out without auth gives 401.
  - **Confirm email:**
    - the right code returns 200 with `AuthResponse`, `email_confirmed` true and a new access token whose claim `email_confirmed` is true;
    - a wrong code gives 400 `invalid_code`;
    - an already-confirmed account gives 400 `already_confirmed`.
  - **Resend:**
    - returns 204 and sends an email;
    - a second call within 60 s gives 429 `throttled` with `data.retry_after`;
    - for a confirmed user, gives 400 `already_confirmed`.
  - **JWKS:** an anonymous request returns 200 with `keys[0].kid == "rtap-1"`.
  - **Throttle:** the 11th login attempt in a minute gives 429.

- [ ] **Step 2: Run them and confirm they fail.**

- [ ] **Step 3: Implement thin `APIView`s.**
  - **Permissions:**
    - `AllowAny` on register, login, refresh and jwks;
    - the default on logout and confirm.
  - **Throttling:** `throttle_scope`: `auth_register`, `auth_login`, `auth_refresh`, and `auth_code` on confirm and resend.
  - **Schema:** every view gets `@extend_schema(request=..., responses={2xx: ..., **error_responses(...)})`.
  - **Behavior:**
    - register runs `validate_password(password, user=User(email=...))`;
    - confirm sets `email_confirmed_at`, then calls `reissue(request.session_obj)`;
    - resend uses `can_send`.

- [ ] **Step 4: Run the tests and the full check list.** Also confirm that `spectacular --validate --fail-on-warn` passes.

- [ ] **Step 5: Commit.** `feat(accounts): add register, login, refresh, logout, email confirmation and jwks`

---

### Task 6: Password reset, change password and me

**Files:**
- Create: `accounts/views/password.py`, `accounts/views/me.py`, `accounts/tests/test_password.py`, `accounts/tests/test_me.py`
- Modify: `accounts/serializers.py`, `accounts/urls.py`

**Interfaces:**
- Consumes: Tasks 1–5.
- Produces:
  - **Route names:** `auth-password-forgot`, `auth-password-reset`, `me`, `me-change-password`.
  - **Serializers:**
    - `ForgotPasswordSerializer`: `email`
    - `ResetPasswordSerializer`: `email`, `code`, `new_password`, `device_label` optional
    - `ChangePasswordSerializer`: `current_password`, `new_password`

- [ ] **Step 1: Write failing tests:**
  - **Forgot password:**
    - for an active user, returns 204 and sends one email with a code;
    - for an unknown email or a disabled user, returns 204 with an empty outbox;
    - within the cooldown, returns 204 and sends no second email;
    - for a pending account, returns 204 and sends an email.
  - **Reset:**
    - the right code returns 200 with `AuthResponse`;
    - the old password then fails, and the new one works;
    - every earlier session is revoked with reason `password_reset`;
    - an unconfirmed user becomes confirmed;
    - a pending user is restored (`deletion_due_at` is cleared).
  - **Failed resets:**
    - user A's code with user B's email gives 400 `invalid_code`;
    - an unknown email gives 400 `invalid_code`;
    - a weak new password gives 400 with `fields.new_password`.
  - **Change password:**
    - the right current password returns 204;
    - other sessions are revoked with reason `password_change`, and the current one stays live;
    - a wrong current password gives 400 `invalid` with `fields.current_password`.
  - **Me:**
    - GET returns `User` for an unconfirmed user too;
    - PATCH `{"preferred_callsign": " alpha 1 "}` stores `ALPHA 1`;
    - PATCH can't change `email`, `public_id` or `email_confirmed` (they're ignored, and the row is unchanged);
    - without auth, gives 401.

- [ ] **Step 2: Run them and confirm they fail.**

- [ ] **Step 3: Implement it.**
  - **Throttle:** `throttle_scope="auth_code"` on forgot and reset.
  - **Me** is a `RetrieveUpdateAPIView` with `get_object = request.user`, and PATCH only (`http_method_names = ["get", "patch"]`).
  - **Reset**, in one `transaction.atomic()`:
    1. set the password;
    2. `revoke_all(user, "password_reset")`;
    3. set `email_confirmed_at` if it's empty;
    4. clear the deletion fields;
    5. call `start_session`.

- [ ] **Step 4: Run the tests and the full check list.**

- [ ] **Step 5: Commit.** `feat(accounts): add password reset, change password and me endpoints`

---

### Task 7: Account deletion, restore, purge job, deactivation and lookup

**Files:**
- Create: `accounts/lifecycle.py`, `accounts/views/account.py`, `accounts/views/lookup.py`, `accounts/management/commands/purge_deleted_accounts.py`, `accounts/tests/test_deletion.py`, `accounts/tests/test_lookup.py`
- Modify: `accounts/serializers.py`, `accounts/urls.py`, `config/settings.py` (`ACCOUNT_DELETION_DAYS=30`), `.env.example`

**Interfaces:**
- Consumes: Tasks 1–6.
- Produces:
  - `accounts.lifecycle`:
    - `schedule_deletion(user)`: sets the deletion fields, `revoke_all("deletion")` and sends the email.
    - `restore(user)`
    - `deactivate(user)`: sets `is_active=False` and `revoke_all("deactivated")`.
    - `reactivate(user)`
    - `purge(user)`: adds a `RetiredPublicId`, then deletes the user.
    - `purge_due(now=None) -> int`
  - **Route names:** `me-delete`, `auth-restore`, `user-lookup` (path `users/lookup/<str:public_id>/`).
  - **Serializers:**
    - `PublicUserSerializer` [`PublicUser`]: `public_id`, `preferred_callsign`
    - `DeleteAccountSerializer`: `password`
    - `RestoreSerializer`: `email`, `password`, `device_label` optional

- [ ] **Step 1: Write failing tests:**
  - **Delete:**
    - the right password returns 204;
    - `deletion_due_at` is now + 30 days;
    - all sessions are revoked, and the next request gives 401 `session_revoked`;
    - one email is sent;
    - a wrong password gives 400 `fields.password`.
  - **Restore:**
    - a pending account returns 200 with `AuthResponse`, and the deletion fields are cleared;
    - a non-pending account gives 400 `not_pending_deletion`;
    - a wrong password gives 401 `invalid_credentials`;
    - an inactive account gives 403 `account_disabled`.
  - **Purge:**
    - `purge_due` deletes only accounts past their due date and returns the count;
    - the user's sessions and codes are gone;
    - the public ID is in `RetiredPublicId`;
    - the same email can register again.
  - **Command:** `call_command("purge_deleted_accounts")` prints the count.
  - **Deactivate:** revokes sessions with reason `deactivated`.
  - **Lookup (confirmed caller):**
    - ` k7qm4xrt ` returns 200 with exactly the keys `{"public_id", "preferred_callsign"}`, and no email anywhere in the body;
    - a pending or inactive target gives 404 `not_found`;
    - junk input or 50 characters gives 404 `not_found`;
    - an unconfirmed caller gives 403 `email_not_confirmed`;
    - an anonymous caller gives 401;
    - the 31st call in a minute gives 429.

- [ ] **Step 2: Run them and confirm they fail.**

- [ ] **Step 3: Implement it.**
  - **Restore** uses `check_credentials`, but treats pending as the success path. It uses `throttle_scope = "auth_login"`.
  - **Lookup:**
    - `normalize_public_id` returning `None` gives 404;
    - the query is `User.objects.filter(public_id=pid, is_active=True, deletion_due_at__isnull=True)`;
    - `permission_classes = [IsAuthenticated, IsEmailConfirmed]`, `throttle_scope = "user_lookup"`.
  - **Purge** deletes each user in its own transaction and logs the count with the `accounts` logger.

- [ ] **Step 4: Run the tests and the full check list.**

- [ ] **Step 5: Commit.** `feat(accounts): add account deletion with restore, purge job and user lookup`

---

### Task 8: django-unfold admin hub

**Files:**
- Create:
  - `core/admin.py` (`BaseAdmin`, `log_admin_action`, `LogEntryAdmin`)
  - `accounts/admin.py`, `accounts/admin_forms.py`, `accounts/admin_dashboard.py`
  - `templates/admin/index.html`
  - `accounts/tests/test_admin.py`
- Modify: `config/settings.py` (`INSTALLED_APPS` starts with `"unfold"`, `"unfold.contrib.filters"`; `UNFOLD`; `TEMPLATES["DIRS"]`; `DJANGO_ADMIN_PATH`), `config/urls.py`, `.env.example`

**Interfaces:**
- Consumes: `accounts.lifecycle`, `accounts.sessions.revoke`, `revoke_all`, `accounts.codes.issue_code`, `accounts.emails`.
- Produces:
  - `core.admin.BaseAdmin(unfold.admin.ModelAdmin)`: `id` and the auto timestamps are read-only, with `list_per_page = 50` and `warn_unsaved_form = True`.
  - `log_admin_action(request, obj, message: str)`: writes an admin `LogEntry` with `CHANGE`. Use the Django 6.1 `LogEntry.objects.log_actions` API.
  - `accounts.admin_dashboard.dashboard_callback(request, context) -> context`: adds the counts and the two lists.

- [ ] **Step 1: Write failing tests** with an `admin_client` that uses a superuser from `create_superuser`:
  - The admin index at `reverse("admin:index")` returns 200 and shows the user totals.
  - The user changelist search finds a user by email, by public ID and by callsign.
  - The filters `?email_confirmed=…` and pending deletion work.
  - The user change page returns 200 and has the Account, Security, Codes and Deletion tabs.
  - **Each action changes the row and writes a `LogEntry`:**
    - confirm email;
    - resend confirmation (an email is sent);
    - send password reset (an email is sent);
    - end all sessions;
    - deactivate, which revokes sessions;
    - reactivate;
    - restore;
    - delete now: the POST confirmation then purges and retires the ID.
  - Unchecking `is_active` in the change form revokes sessions.
  - The add-superuser form creates an email-based user with a hashed password.
  - Ending one session from the Session admin works.
  - The EmailCode admin has no add or change permission, and the change list doesn't show `code_hash`.
  - The LogEntry admin is read-only.
  - The admin URL follows `DJANGO_ADMIN_PATH`: override the setting and reload `config.urls`, then `/backstage/` resolves.

- [ ] **Step 2: Run them and confirm they fail.**

- [ ] **Step 3: Implement it, following unfold's docs for the installed version.**
  - **User admin:**
    - `UserAdmin(BaseAdmin, django.contrib.auth.admin.UserAdmin)` with the unfold forms (`unfold.forms.AdminPasswordChangeForm`), plus creation and change forms in `admin_forms.py` keyed on email.
    - Tabbed fieldsets use `"classes": ["tab"]`.
    - `list_display`: email, public_id, preferred_callsign, a confirmed badge (`@display(label=True)`), last_login, date_joined.
    - `search_fields`: email, public_id, preferred_callsign.
    - `list_filter`: confirmed (a custom `SimpleListFilter`), `is_active`, pending deletion (custom), `is_staff`, and `date_joined` (unfold range filter).
    - Inlines: `SessionInline` and `EmailCodeInline`, both read-only, with no add.
    - Row and bulk actions through unfold's `@action`, plus `actions_detail`.
    - "Delete now" goes through a confirmation template.
    - `save_model` calls `lifecycle.deactivate` when `is_active` turns off.
  - **Other models:**
    - `SessionAdmin` has a live/revoked filter and an end-sessions action.
    - `EmailCodeAdmin` is read-only and excludes `code_hash`.
    - `RetiredPublicIdAdmin` is read-only.
    - `Group` is re-registered with unfold.
  - **Unfold settings and dashboard:**
    - `UNFOLD`: `SITE_TITLE "rtap admin"`, `SITE_HEADER "rtap"`, and `DASHBOARD_CALLBACK`.
    - Sidebar groups: Accounts (Users, Sessions, Email codes, Retired IDs), and System (Groups, Change history).
    - `templates/admin/index.html` shows the dashboard cards and lists, using unfold components.
  - **Admin path:** `config/urls.py` uses `path(settings.DJANGO_ADMIN_PATH, admin.site.urls)`, with the default `"admin/"`.

- [ ] **Step 4: Run the tests and the full check list.** Then run `docker compose up --build`, run `docker compose exec web python manage.py createsuperuser`, and click through the dashboard, a user, each action, sessions and codes in the browser.

- [ ] **Step 5: Commit.** `feat(admin): add django-unfold admin hub for accounts`

---

### Task 9: Deployment config, docs and contract check

**Files:**
- Modify: `docker-compose.yml`, `.do/app.yaml`, `.env.example`, `README.md`, `AGENTS.md`, `Dockerfile` (only if a build step needs it)

**Interfaces:**
- Consumes: every env var from Tasks 2–8.
- Produces: nothing new in code.

**All env vars:**

| Variable | Compose (local) | App Platform |
|---|---|---|
| `JWT_PRIVATE_KEY` | unset (dev key file) | SECRET, on web and migrate |
| `JWT_KEY_ID` | | `rtap-1` |
| `JWT_PREVIOUS_PUBLIC_KEY`, `JWT_PREVIOUS_KEY_ID` | | commented example |
| `JWT_AUDIENCE`, `JWT_ISSUER` | | `rtap`, `rtap-api` |
| `JWT_ALLOW_DEV_KEY` | `true` | `false` |
| `AUTH_ACCESS_TOKEN_MINUTES`, `AUTH_REFRESH_INACTIVITY_DAYS`, `AUTH_REFRESH_GRACE_SECONDS` | defaults | defaults |
| `ACCOUNT_DELETION_DAYS` | default | default |
| `EMAIL_BACKEND` | console | smtp |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS` | | gmail defaults |
| `EMAIL_HOST_USER` | | value |
| `EMAIL_HOST_PASSWORD` | | SECRET |
| `DEFAULT_FROM_EMAIL` | | placeholder |
| `CACHE_URL` | unset (database cache) | unset |
| `DJANGO_ADMIN_PATH` | `admin/` | placeholder to change |

- [ ] **Step 1: Update compose, `.env.example` and `.do/app.yaml`** with the table.
  - The compose command becomes `migrate && createcachetable && runserver`.
  - The migrate job's `run_command` becomes `sh -c "python manage.py migrate --noinput && python manage.py createcachetable"`.

- [ ] **Step 2: Schedule the purge job.**
  - Check DigitalOcean's current App Platform docs for scheduled jobs. If they're supported, add a daily job running `python manage.py purge_deleted_accounts` with the web service's env vars.
  - If not, document the simplest supported alternative in the README and `AGENTS.md`, and say which one was chosen in the commit body.

- [ ] **Step 3: Update the docs.**
  - **README:**
    - how to generate a production key: `openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048`;
    - the key rotation steps (current becomes previous);
    - email setup with a Google Workspace app password;
    - creating the first superuser;
    - running the purge job.
  - **`AGENTS.md` layout:** add `accounts/`, and note that the admin path is configurable.

- [ ] **Step 4: Verify.**
  - Run the full check list, plus `uv run python manage.py spectacular --file /tmp/schema.yml --validate --fail-on-warn`.
  - Run `docker compose down -v && docker compose up --build`, then exercise the flow with curl. Expected results:
    - register returns 201, and the code appears in `docker compose logs web`;
    - confirming returns 200;
    - lookup by the user's own public ID returns 200.

- [ ] **Step 5: Commit.** `chore: wire auth and email config into compose and app platform`
