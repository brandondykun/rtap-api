"""Which Terms and Privacy Policy versions are current, and whether a user has agreed to them."""

from django.core.cache import cache
from rest_framework import status

from accounts.models import TermsAcceptance
from core.exceptions import ApiError
from core.models import LEGAL_CACHE_KEY as CACHE_KEY
from core.models import LegalDocument

CACHE_SECONDS = 60
NOTHING_PUBLISHED = "none"  # cached in place of None, which the cache can't tell from a miss

# (url name, method or None for any) a signed-in account behind on the Terms may still call.
# Refresh and Restore have no authentication, so they never reach the check; they're listed
# so they stay open if that changes. The legal documents have no authentication either.
ALLOWED_WHILE_BEHIND: set[tuple[str, str | None]] = {
    ("me", "GET"),
    ("me-agree-terms", None),
    ("auth-logout", None),
    ("me-delete", None),
    ("auth-refresh", None),
    ("auth-restore", None),
    # Stopping sharing is a privacy action: a position must be removable whatever the Terms.
    ("live-position", "DELETE"),
    ("live-position-clear", "DELETE"),
    # Staging-only test setup (testsetup/): a test may publish a new version, then reset, which
    # agrees to it. 404 everywhere else.
    ("test-setup-reset", None),
    ("test-setup-legal", None),
    ("test-setup-accounts", None),
    ("test-setup-email-code", None),
    ("test-setup-positions", "GET"),
    ("test-setup-agreements", "GET"),
    ("test-setup-limits", None),
}


def current_versions() -> tuple[LegalDocument, LegalDocument] | None:
    """(terms, privacy), the current published version of each; None when either has none.
    Cached briefly, the "nothing published" answer too, because every authenticated request
    asks; saving or deleting a LegalDocument clears it."""
    cached = cache.get(CACHE_KEY)
    if cached == NOTHING_PUBLISHED:
        return None
    if cached is not None:
        return cached
    terms = LegalDocument.objects.current(LegalDocument.Kind.TERMS)
    privacy = LegalDocument.objects.current(LegalDocument.Kind.PRIVACY)
    if terms is None or privacy is None:
        cache.set(CACHE_KEY, NOTHING_PUBLISHED, CACHE_SECONDS)
        return None
    cache.set(CACHE_KEY, (terms, privacy), CACHE_SECONDS)
    return terms, privacy


def needs_terms(user) -> bool:
    """True when documents are published and the user hasn't agreed to exactly the current pair."""
    current = current_versions()
    if current is None:
        return False
    terms, privacy = current
    return not TermsAcceptance.objects.filter(user=user, terms=terms, privacy=privacy).exists()


def record_agreement(user, terms: LegalDocument, privacy: LegalDocument) -> TermsAcceptance:
    return TermsAcceptance.objects.create(user=user, terms=terms, privacy=privacy)


def terms_unavailable() -> ApiError:
    return ApiError(
        "terms_unavailable",
        "The Terms and Privacy Policy aren't available right now. Try again later.",
        status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def terms_needed_error() -> ApiError:
    return ApiError(
        "terms_needed",
        "Your account needs to agree to the current Terms and Privacy Policy."
        " Open RTAP and agree to them, then try again.",
        status.HTTP_403_FORBIDDEN,
    )


def allowed_while_behind(url_name: str | None, method: str) -> bool:
    return (url_name, method) in ALLOWED_WHILE_BEHIND or (url_name, None) in ALLOWED_WHILE_BEHIND
