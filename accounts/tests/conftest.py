from datetime import date

import pytest

from accounts.tests.helpers import publish
from core.models import LegalDocument


@pytest.fixture
def published_pair(db):
    """A newer Terms and Privacy Policy pair (2026-12-01), published over the seeded one."""
    return (
        publish(LegalDocument.Kind.TERMS, date(2026, 12, 1)),
        publish(LegalDocument.Kind.PRIVACY, date(2026, 12, 1)),
    )
