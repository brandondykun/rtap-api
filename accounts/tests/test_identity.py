import re

import pytest
from django.core.exceptions import ValidationError

from accounts.identity import (
    generate_public_id,
    normalize_callsign,
    normalize_public_id,
)


def test_generated_public_id_shape():
    pid = generate_public_id()
    assert re.fullmatch(
        r"[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{4}-[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{4}", pid
    )


@pytest.mark.parametrize("raw", ["k7qm4xrt", " K7QM-4XRT ", "K7QM4XRT", "k7qm-4xrt"])
def test_normalize_public_id_variants(raw):
    assert normalize_public_id(raw) == "K7QM-4XRT"


@pytest.mark.parametrize("raw", ["", "K7QM-4XR", "K7QM-4XRTT", "O0I1-L000", "x" * 50, "K7QM_4XRT"])
def test_normalize_public_id_rejects(raw):
    assert normalize_public_id(raw) is None


@pytest.mark.parametrize(
    "raw,expected", [(" alpha 1 ", "ALPHA 1"), ("", ""), ("bravo-2", "BRAVO-2")]
)
def test_normalize_callsign(raw, expected):
    assert normalize_callsign(raw) == expected


@pytest.mark.parametrize("raw", ["-ALPHA", "A" * 17, "ALPHA!"])
def test_normalize_callsign_rejects(raw):
    with pytest.raises(ValidationError) as exc:
        normalize_callsign(raw)
    assert exc.value.code == "invalid_callsign"


def test_normalize_callsign_collapses_spaces():
    assert normalize_callsign("  hawk   2 ") == "HAWK 2"
