"""The admin wears the app's icon: as the browser tab's favicon and beside RTAP at the top left."""

import pytest
from django.contrib.staticfiles import finders
from django.test import Client
from django.urls import reverse

from accounts.models import User
from conftest import PASSWORD


@pytest.fixture(autouse=True)
def _plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def admin_page(db):
    client = Client()
    client.force_login(User.objects.create_superuser("admin@example.com", PASSWORD))
    res = client.get(reverse("admin:index"))
    assert res.status_code == 200
    return res.content.decode()


def test_the_app_icon_is_the_favicon(admin_page):
    assert 'rel="icon"' in admin_page
    assert "core/brand/favicon-32.png" in admin_page
    assert "core/brand/apple-touch-icon.png" in admin_page


def test_the_app_icon_sits_left_of_rtap(admin_page):
    assert "core/brand/icon-76.png" in admin_page


@pytest.mark.parametrize("name", ["favicon-32.png", "apple-touch-icon.png", "icon-76.png"])
def test_the_icon_files_exist(name):
    assert finders.find(f"core/brand/{name}")


def _rgba(path):
    """An 8-bit RGBA PNG's pixels, as rows of (r, g, b, a), read with the standard library."""
    import struct
    import zlib

    data = open(path, "rb").read()
    pos, idat, width, height = 8, b"", 0, 0
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind, body = data[pos + 4 : pos + 8], data[pos + 8 : pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", body[:10])
            assert (depth, colour) == (8, 6), "expected 8-bit RGBA"
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    raw, stride, rows, prev = zlib.decompress(idat), width * 4, [], bytearray(width * 4)
    for y in range(height):
        start = y * (stride + 1)
        kind, line = raw[start], bytearray(raw[start + 1 : start + 1 + stride])
        for i in range(stride):
            left = line[i - 4] if i >= 4 else 0
            up, corner = prev[i], prev[i - 4] if i >= 4 else 0
            if kind == 1:
                line[i] = (line[i] + left) & 0xFF
            elif kind == 2:
                line[i] = (line[i] + up) & 0xFF
            elif kind == 3:
                line[i] = (line[i] + (left + up) // 2) & 0xFF
            elif kind == 4:
                p = left + up - corner
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - corner)
                best = left if pa <= pb and pa <= pc else up if pb <= pc else corner
                line[i] = (line[i] + best) & 0xFF
        rows.append([tuple(line[x * 4 : x * 4 + 4]) for x in range(width)])
        prev = line
    return rows


@pytest.mark.parametrize("name", ["favicon-32.png", "icon-76.png"])
def test_the_icon_has_rounded_corners(name):
    # The tab's favicon and the sidebar's icon have round (clear) corners; the middle is the icon.
    # The Apple touch icon stays square: iOS rounds it itself and fills clear corners black.
    rows = _rgba(finders.find(f"core/brand/{name}"))
    size = len(rows)
    for x, y in [(0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1)]:
        assert rows[y][x][3] == 0, f"corner {x},{y} is not clear"
    assert rows[size // 2][size // 2][3] == 255
    assert rows[0][size // 2][3] == 255  # the top edge's middle is still the icon
