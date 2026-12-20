"""Django settings for the rtap API.

All environment-specific values come from environment variables so the same
image runs locally (docker compose / .env) and on DigitalOcean App Platform.
"""

import os
from pathlib import Path

import dj_database_url
from django.templatetags.static import static
from django.urls import reverse_lazy

from config.security import check_admin_path
from config.test_setup import parse_accounts, validate
from core.monitoring import init_sentry, traces_rate

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


DEBUG = env_bool("DJANGO_DEBUG", False)

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is off")
    SECRET_KEY = "dev-insecure-secret-key"

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    # unfold must come before django.contrib.admin so its templates win.
    "unfold",
    "unfold.contrib.filters",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third party
    "rest_framework",
    "drf_spectacular",
    "channels",
    # Local
    "core",
    "accounts",
    "missions",
    "subscriptions",
    "live",
    "testsetup",
]

MIDDLEWARE = [
    # First: App Platform's health check must pass whatever its Host header (see the class).
    "core.middleware.HealthCheckMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Database: DATABASE_URL (App Platform injects this for attached databases).
# Falls back to SQLite so tests and quick local runs work without Postgres.
DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
        conn_health_checks=True,
    )
}

# Cache (throttling, code attempt counters): CACHE_URL unset uses the database cache table
# (create it with `manage.py createcachetable`); locmem:// for tests; redis(s):// for Redis.
CACHE_URL = os.environ.get("CACHE_URL", "")
if CACHE_URL.startswith(("redis://", "rediss://")):
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": CACHE_URL,
        }
    }
elif CACHE_URL.startswith("locmem://"):
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "rtap_cache",
        }
    }

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# App Platform terminates TLS at its load balancer.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# Outgoing email (Django 6.1 MAILERS) through Resend's SMTP server: username "resend", password the
# Resend API key. Port 2587 (STARTTLS) because DigitalOcean may block 587 and 465 outbound. Only the
# SMTP backend takes connection options; the console backend rejects them.
_email_backend = os.environ.get(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend"
    if DEBUG
    else "django.core.mail.backends.smtp.EmailBackend",
)
_SMTP = "django.core.mail.backends.smtp.EmailBackend"
_smtp_options = {
    "host": os.environ.get("EMAIL_HOST", "smtp.resend.com"),
    "port": int(os.environ.get("EMAIL_PORT", "2587")),
    "use_tls": env_bool("EMAIL_USE_TLS", True),
    "username": os.environ.get("EMAIL_HOST_USER", "resend"),
    "password": os.environ.get("EMAIL_HOST_PASSWORD", ""),
    # Never hang a request on a slow mail server; a failed send is logged.
    "timeout": 10,
}
MAILERS = {
    "default": {
        "BACKEND": _email_backend,
        "OPTIONS": _smtp_options if _email_backend == _SMTP else {},
    },
    # Always real SMTP, for `manage.py send_test_email --smtp`: sends for real in development
    # while the app's own emails stay on the console.
    "smtp": {"BACKEND": _SMTP, "OPTIONS": _smtp_options},
}
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "RTAP <no-reply@mail.rtap.app>")

# JWT signing (RS256). JWT_PRIVATE_KEY is a PEM; literal "\n" sequences are turned into newlines
# so it fits in a single-line env var. During a key change, publish the old public key as
# JWT_PREVIOUS_PUBLIC_KEY / JWT_PREVIOUS_KEY_ID so tokens it signed keep verifying.
JWT_PRIVATE_KEY = os.environ.get("JWT_PRIVATE_KEY", "").replace("\\n", "\n").strip()
JWT_KEY_ID = os.environ.get("JWT_KEY_ID", "rtap-1")
JWT_PREVIOUS_PUBLIC_KEY = os.environ.get("JWT_PREVIOUS_PUBLIC_KEY", "").replace("\\n", "\n").strip()
JWT_PREVIOUS_KEY_ID = os.environ.get("JWT_PREVIOUS_KEY_ID", "")
JWT_AUDIENCE = os.environ.get("JWT_AUDIENCE", "rtap")
JWT_ISSUER = os.environ.get("JWT_ISSUER", "rtap-api")
# The sync pass's audience: the only one PowerSync accepts (access tokens can't open sync).
JWT_SYNC_AUDIENCE = os.environ.get("JWT_SYNC_AUDIENCE", "rtap-sync")
# Without a key, a local one is generated in BASE_DIR/.jwt-dev-key.pem (never in production).
JWT_ALLOW_DEV_KEY = env_bool("JWT_ALLOW_DEV_KEY", DEBUG)
if not JWT_PRIVATE_KEY and not JWT_ALLOW_DEV_KEY:
    raise RuntimeError("JWT_PRIVATE_KEY must be set when JWT_ALLOW_DEV_KEY is off")

AUTH_ACCESS_TOKEN_MINUTES = int(os.environ.get("AUTH_ACCESS_TOKEN_MINUTES", "15"))
AUTH_REFRESH_INACTIVITY_DAYS = int(os.environ.get("AUTH_REFRESH_INACTIVITY_DAYS", "180"))
AUTH_REFRESH_GRACE_SECONDS = int(os.environ.get("AUTH_REFRESH_GRACE_SECONDS", "30"))
ACCOUNT_DELETION_DAYS = int(os.environ.get("ACCOUNT_DELETION_DAYS", "30"))

# Sync: the PowerSync service URL handed to the app with each sync pass. Empty means sync isn't
# offered (POST sync/token/ answers 503 sync_unavailable). A pass lives SYNC_TOKEN_MINUTES, never
# past the end of the user's subscription.
POWERSYNC_URL = os.environ.get("POWERSYNC_URL", "")
SYNC_TOKEN_MINUTES = int(os.environ.get("SYNC_TOKEN_MINUTES", "5"))

# Development only: lets a confirmed user turn a test subscription on and off.
SUBSCRIPTION_TEST_GRANTS = env_bool("SUBSCRIPTION_TEST_GRANTS", False)

# Store purchases through RevenueCat. The webhook (POST /api/v1/subscriptions/revenuecat/) only
# accepts requests whose Authorization header is exactly REVENUECAT_WEBHOOK_AUTH (the value set on
# the RevenueCat webhook); empty turns the webhook off (404). Each event makes the server fetch the
# customer with REVENUECAT_API_KEY, a secret (sk_) key, and mirror their purchases.
REVENUECAT_WEBHOOK_AUTH = os.environ.get("REVENUECAT_WEBHOOK_AUTH", "")
REVENUECAT_API_KEY = os.environ.get("REVENUECAT_API_KEY", "")

# Live locations: members of a shared mission see each other over a websocket (uvicorn serves
# ASGI). Redis carries the channel layer and the position store; without REDIS_URL the channel
# layer stays in process, which is only right for tests and a single local process.
LIVE_LOCATIONS_ENABLED = env_bool("LIVE_LOCATIONS_ENABLED", False)
REDIS_URL = os.environ.get("REDIS_URL") or None
ASGI_APPLICATION = "config.asgi.application"


def channel_layers(redis_url):
    """The channel layer: Redis when there is one, with socket timeouts so a Redis that stops
    answering fails calls instead of hanging them. Reads get 10 s because channels_redis blocks on
    Redis for up to 5 s waiting for a message; a shorter read timeout would fail every idle wait.
    """
    if not redis_url:
        return {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
    host = {"address": redis_url, "socket_connect_timeout": 2, "socket_timeout": 10}
    return {
        "default": {"BACKEND": "channels_redis.core.RedisChannelLayer", "CONFIG": {"hosts": [host]}}
    }


CHANNEL_LAYERS = channel_layers(REDIS_URL)

# App Platform redirects HTTP->HTTPS at its edge; SECURE_SSL_REDIRECT would break its
# internal plain-HTTP health checks. HSTS can be enabled once the custom domain is final.
SILENCED_SYSTEM_CHECKS = ["security.W004", "security.W008"]

# The sync upload accepts bodies up to SiteSettings.max_upload_bytes (10 MiB by default) and
# must read anything a little bigger too, so one oversized operation is stored and refused
# instead of cut off. Twice the default. Raising max_upload_bytes in the admin above half of
# this needs this (and any proxy body limit) raised too, or bigger bodies get 413.
DATA_UPLOAD_MAX_MEMORY_SIZE = 2 * 10_485_760

REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # Bearer JWTs only. The admin keeps Django session sign-in through the middleware; API
    # session auth stays off so CSRF never applies to the API.
    "DEFAULT_AUTHENTICATION_CLASSES": ["accounts.authentication.BearerAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"]
    + (["rest_framework.renderers.BrowsableAPIRenderer"] if DEBUG else []),
    "EXCEPTION_HANDLER": "core.exceptions.api_exception_handler",
    # Throttles identify anonymous clients by IP. 0 uses REMOTE_ADDR and ignores X-Forwarded-For;
    # N > 0 trusts the Nth address from the right of X-Forwarded-For (the one the platform proxy
    # appended). Never leave it unset: DRF would then key on the whole client-supplied header.
    "NUM_PROXIES": int(os.environ.get("DRF_NUM_PROXIES", "0")),
}

# Admin (django-unfold). Staging and production keep it at a hidden path, a DigitalOcean secret;
# a server refuses to start at admin/ (checked once SENTRY_ENVIRONMENT is read, below).
DJANGO_ADMIN_PATH = os.environ.get("DJANGO_ADMIN_PATH", "admin/")

UNFOLD = {
    "SITE_TITLE": "RTAP admin",
    "SITE_HEADER": "RTAP",
    "SITE_SYMBOL": "map",
    # The app's icon beside RTAP at the top left, and as the browser tab's icon
    # (core/static/core/brand/, made from map/assets/images/icon.png).
    "SITE_ICON": lambda request: static("core/brand/icon-76.png"),
    "SITE_FAVICONS": [
        {
            "rel": "icon",
            "sizes": "32x32",
            "type": "image/png",
            "href": lambda request: static("core/brand/favicon-32.png"),
        },
        {
            "rel": "apple-touch-icon",
            "sizes": "180x180",
            "href": lambda request: static("core/brand/apple-touch-icon.png"),
        },
    ],
    "SITE_URL": "/api/docs/",
    "DASHBOARD_CALLBACK": "accounts.admin_dashboard.dashboard_callback",
    "SHOW_VIEW_ON_SITE": False,
    # Match the mobile app (map/src/theme/tokens.ts): dark only, stone surfaces, amber accent.
    # These are the Tailwind v3 stone and amber scales the app's palette is taken from.
    "THEME": "dark",
    "COLORS": {
        "base": {
            "50": "#fafaf9",
            "100": "#f5f5f4",
            "200": "#e7e5e4",
            "300": "#d6d3d1",
            "400": "#a8a29e",
            "500": "#78716c",
            "600": "#57534e",
            "700": "#44403c",
            "800": "#292524",
            "900": "#1c1917",
            "950": "#0c0a09",
        },
        "primary": {
            "50": "#fffbeb",
            "100": "#fef3c7",
            "200": "#fde68a",
            "300": "#fcd34d",
            "400": "#fbbf24",
            "500": "#f59e0b",
            "600": "#d97706",
            "700": "#b45309",
            "800": "#92400e",
            "900": "#78350f",
            "950": "#451a03",
        },
    },
    "COMMAND": {"search_models": True},
    "SIDEBAR": {
        "show_search": True,
        "show_all_applications": True,
        "navigation": [
            {
                "items": [
                    {
                        "title": "Dashboard",
                        "icon": "dashboard",
                        "link": reverse_lazy("admin:index"),
                    },
                ],
            },
            {
                "title": "Accounts",
                "items": [
                    {
                        "title": "Users",
                        "icon": "person",
                        "link": reverse_lazy("admin:accounts_user_changelist"),
                    },
                    {
                        "title": "Sessions",
                        "icon": "devices",
                        "link": reverse_lazy("admin:accounts_session_changelist"),
                    },
                    {
                        "title": "Email codes",
                        "icon": "pin",
                        "link": reverse_lazy("admin:accounts_emailcode_changelist"),
                    },
                    {
                        "title": "Retired IDs",
                        "icon": "badge",
                        "link": reverse_lazy("admin:accounts_retiredpublicid_changelist"),
                    },
                ],
            },
            {
                "title": "System",
                "items": [
                    {
                        "title": "Groups",
                        "icon": "group",
                        "link": reverse_lazy("admin:auth_group_changelist"),
                    },
                    {
                        "title": "Change history",
                        "icon": "history",
                        "link": reverse_lazy("admin:admin_logentry_changelist"),
                    },
                ],
            },
        ],
    },
}

SPECTACULAR_SETTINGS = {
    "TITLE": "rtap API",
    "VERSION": "0.1.0",
    "DESCRIPTION": (
        "Backend for rtap, the offline-first tactical map app. The app works fully offline; this"
        " API adds accounts, sharing missions with other users, and the upload side of sync.\n\n"
        "**Auth:** send `Authorization: Bearer <access token>`. Tokens come from register, login,"
        " refresh, confirm email, reset password and restore. Most sharing endpoints also need a"
        " confirmed email (`403 email_not_confirmed`).\n\n"
        "**Errors** share one shape: `{code, detail, data?}`. `code` is a stable machine-readable"
        " value; `detail` is a human-readable message to show the user."
    ),
    # Sections in the docs, in this order. Each endpoint picks one with `tags=[...]`.
    "TAGS": [
        {"name": "Health", "description": "Is the server up and can it reach the database."},
        {
            "name": "Legal",
            "description": (
                "The Terms and Privacy Policy text, by version. Public; no sign-in needed."
            ),
        },
        {
            "name": "Auth",
            "description": (
                "Sign up, sign in, keep a session alive, confirm the email address, reset a"
                " forgotten password, and cancel a scheduled account deletion. Public endpoints"
                " except where noted."
            ),
        },
        {
            "name": "Account",
            "description": "The signed-in user's own profile, password and account deletion.",
        },
        {"name": "Users", "description": "Find another user by their public ID to invite them."},
        {
            "name": "Invites",
            "description": (
                "Invite users to a mission and answer invites. Any member can invite; the"
                " invitee accepts or declines. Sending and accepting need sharing to be on."
            ),
        },
        {
            "name": "Members",
            "description": (
                "Who is in a mission, leaving it, and the owner removing members (keep a copy)"
                " or force removing them (deleted from their device)."
            ),
        },
        {
            "name": "Departures",
            "description": (
                "Missions the user has lost access to (removed, or the owner deleted it) whose"
                " local copy the device still has to make. Copy first, then acknowledge."
            ),
        },
        {
            "name": "Sync",
            "description": (
                "Where the app uploads its offline changes to shared missions (the PowerSync"
                " upload queue). Downloads come through PowerSync, not this API."
            ),
        },
        {
            "name": "Events",
            "description": (
                "A mission's log of every change: map edits, members, invites and the mission"
                " itself."
            ),
        },
    ],
    # Keep endpoints in URL order inside each section (register, login, refresh, ...).
    "SORT_OPERATIONS": False,
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "ENUM_NAME_OVERRIDES": {
        "ErrorCodeEnum": "core.schema.ERROR_CODES",
        "SetAsideReasonEnum": "missions.upload_serializers.SET_ASIDE_REASONS",
        "DepartureReasonEnum": "missions.models.MissionDeparture.Reason",
        # Two `source` fields with different choices: name both, so neither gets a hashed name.
        "SourceEnum": "subscriptions.models.Subscription.Source",
        "LivePositionSourceEnum": "live.protocol.SOURCES",
        # Sync upload operation components pin op and type to one value each.
        "UploadOpPutEnum": ["PUT"],
        "UploadOpPatchEnum": ["PATCH"],
        "UploadOpDeleteEnum": ["DELETE"],
        "UploadTypeMissionsEnum": ["missions"],
        "UploadTypeMapItemsEnum": ["map_items"],
        "UploadTypeOverlaysEnum": ["overlays"],
        "UploadTypeMapItemOverlaysEnum": ["map_item_overlays"],
    },
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("DJANGO_LOG_LEVEL", "INFO")},
}

# Error reporting (Sentry): off unless SENTRY_DSN is set. What is sent, and what never is:
# core/monitoring.py.
SENTRY_DSN = os.environ.get("SENTRY_DSN", "")
SENTRY_ENVIRONMENT = os.environ.get("SENTRY_ENVIRONMENT", "development")
SENTRY_RELEASE = os.environ.get("SENTRY_RELEASE", "")
SENTRY_TRACES_SAMPLE_RATE = traces_rate(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0"))
init_sentry(SENTRY_DSN, SENTRY_ENVIRONMENT, SENTRY_RELEASE, SENTRY_TRACES_SAMPLE_RATE)
check_admin_path(DJANGO_ADMIN_PATH, SENTRY_ENVIRONMENT)

# Staging only: see docs/superpowers/specs/2026-12-17-staging-test-setup-design.md
TEST_SETUP_ENABLED = env_bool("TEST_SETUP_ENABLED", False)
TEST_SETUP_ACCOUNTS = parse_accounts(os.environ.get("TEST_SETUP_ACCOUNTS", ""))
# The accounts test-setup/accounts/ may make and purge and email-code/ may swap codes for
# (users 4 and 5), so a flow can never wipe a long-lived test account.
TEST_SETUP_THROWAWAY = parse_accounts(os.environ.get("TEST_SETUP_THROWAWAY", ""))
validate(TEST_SETUP_ENABLED, TEST_SETUP_ACCOUNTS, SENTRY_ENVIRONMENT)
