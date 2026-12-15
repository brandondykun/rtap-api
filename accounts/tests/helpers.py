from django.test import TestCase
from django.utils import timezone

from core.models import LegalDocument


def travel(monkeypatch, delta):
    """Move Django's clock (timezone.now) by delta. PyJWT keeps the real clock."""
    target = timezone.now() + delta
    monkeypatch.setattr(timezone, "now", lambda: target)
    return target


def publish(kind, version):
    """Create and publish a LegalDocument of this kind and version, as if committed: the cache of
    the current pair is cleared on commit, which a test's own transaction never reaches."""
    with TestCase.captureOnCommitCallbacks(execute=True):
        document = LegalDocument.objects.create(
            kind=kind, version=version, title=kind.label, body="Body"
        )
        document.publish()
    return document


def agree_to_current(user):
    """Record that the user agreed to the current Terms and Privacy Policy, as signing up does.
    Tests get the seeded pair, so a user made without signing up is otherwise behind."""
    from accounts.terms import record_agreement

    # Straight from the database, not current_versions(), so the cache stays empty and a test
    # that bulk-deletes the documents (which skips the model's cache clearing) isn't misled.
    terms = LegalDocument.objects.current(LegalDocument.Kind.TERMS)
    privacy = LegalDocument.objects.current(LegalDocument.Kind.PRIVACY)
    if terms is not None and privacy is not None:
        record_agreement(user, terms, privacy)
    return user
