"""Which Terms and Privacy Policy versions are current, and whether a user has agreed to them."""

from django.core.cache import cache
from rest_framework import status

from accounts.models import TermsAcceptance
from core.exceptions import ApiError
from core.models import LegalDocument

CACHE_KEY = "legal:current"
CACHE_SECONDS = 60


def current_versions() -> tuple[LegalDocument, LegalDocument] | None:
    """(terms, privacy), the current published version of each; None when either has none.
    Cached briefly because every authenticated request asks; publishing clears it."""
    cached = cache.get(CACHE_KEY)
    if cached is not None:
        return cached
    terms = LegalDocument.objects.current(LegalDocument.Kind.TERMS)
    privacy = LegalDocument.objects.current(LegalDocument.Kind.PRIVACY)
    if terms is None or privacy is None:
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
