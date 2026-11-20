"""Seed version 2026-11-11 of the Terms and the Privacy Policy, from the website's pages, as
published. The text is written out here on purpose: a migration must not depend on files that
can change later."""

import datetime
import uuid

from django.db import migrations
from django.utils import timezone

VERSION = datetime.date(2026, 11, 11)

TERMS_BODY = """\
These terms cover your use of the RTAP app and this website, operated by Eratas Software LLC. By using RTAP you agree to them.

## Training and simulation only

RTAP is a planning and visualization tool for training and simulation. Not for real-world military use or targeting. Do not rely on it for navigation, safety, or any decision where an error could cause harm.

## Accuracy

Positions, grids, distances, directions, altitudes and terrain depend on your device's GPS and on third-party map data, and can be wrong. Always check against an authoritative source.

## Your content

What you create in RTAP is yours. It is stored on your device; you are responsible for keeping copies you need.

## Provided as is

RTAP is provided "as is", without warranties of any kind. To the extent the law allows, Eratas Software LLC is not liable for any loss or damage arising from your use of the app.

## Changes

We may update these terms. The date above shows when they last changed.

## Contact

[support@eratas.dev](mailto:support@eratas.dev)
"""

PRIVACY_BODY = """\
RTAP is built local-first. What you plot stays on your phone. This page explains the little that does leave it, and why.

## What stays on your phone

- Your missions, units, points, lines, polygons, overlays and notes.
- Your settings and profile (such as your callsign).
- Your location. RTAP uses it to show your position (ME) and measure from it. RTAP does not send it to us (see Maps below for Mapbox).

The current version of RTAP has no accounts and no cloud sync. We have no copy of your data.

## Crash and performance reports

To find and fix bugs, release builds send crash reports and a sample of performance data to Sentry, our error monitoring provider. These reports describe what went wrong in the app (for example, an error message and the code involved, plus your device model and app version). They are set up to leave out anything that identifies you or says where you are: no personal information is attached, and grids and coordinates in error messages are removed before they are sent.

## Maps

Map imagery and terrain are loaded from Mapbox. When the map loads tiles, your phone requests them from Mapbox, which handles those requests under [Mapbox's privacy policy](https://www.mapbox.com/legal/privacy). The Mapbox map software in the app may also send Mapbox anonymous usage data, which can include your device's location, to help Mapbox improve its maps.

## App updates

The app checks Expo's update service for small updates to the app itself. These checks don't include your data.

## What we don't do

- No advertising and no ad tracking.
- No selling or sharing of your data.
- No analytics on this website.

## When sync arrives

Cloud sync and team sharing are in development. When they ship, they will be optional and this policy will be updated to explain them before you can turn them on.

## Contact

Questions about privacy: [support@eratas.dev](mailto:support@eratas.dev). RTAP is operated by Eratas Software LLC.
"""


def seed(apps, schema_editor):
    LegalDocument = apps.get_model("core", "LegalDocument")
    now = timezone.now()
    for kind, title, body in (
        ("terms", "Terms of use", TERMS_BODY),
        ("privacy", "Privacy policy", PRIVACY_BODY),
    ):
        LegalDocument.objects.get_or_create(
            kind=kind,
            version=VERSION,
            defaults={"id": uuid.uuid4(), "title": title, "body": body, "published_at": now},
        )


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0003_legaldocument"),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
