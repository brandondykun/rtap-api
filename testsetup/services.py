"""What the test-setup endpoints do (design: docs/superpowers/specs, staging-test-setup)."""

import secrets
import time
import uuid
from datetime import date, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.codes import _hash
from accounts.lifecycle import purge
from accounts.models import EmailCode, TermsAcceptance, User
from accounts.terms import current_versions, needs_terms, record_agreement
from core.models import DEFAULT_MAX_HOSTED_MISSIONS, LegalDocument, SiteSettings
from live import hooks as live_hooks
from missions import events
from missions.field_times import apply_fields
from missions.lifecycle import delete_mission
from missions.models import (
    Mission,
    MissionDeparture,
    MissionInvite,
    MissionJoinRequest,
    MissionMember,
)
from missions.sharing import host_cover_changed, players_changed, start_mission
from subscriptions.models import Subscription
from subscriptions.views import TEST_GRANT_LENGTH


def ensure_test_plan(user: User) -> None:
    """Give `user` a test Battalion subscription (source dev, 10 years) unless one is running."""
    now = timezone.now()
    if Subscription.objects.filter(
        user=user,
        kind=Subscription.Kind.SUBSCRIPTION,
        source=Subscription.Source.DEV,
        starts_at__lte=now,
        expires_at__gt=now,
    ).exists():
        return
    Subscription.objects.create(
        user=user,
        plan=Subscription.Plan.BATTALION,
        kind=Subscription.Kind.SUBSCRIPTION,
        source=Subscription.Source.DEV,
        starts_at=now,
        expires_at=now + TEST_GRANT_LENGTH,
        note="Test setup",
    )
    host_cover_changed(user.pk)


def create_mission(owner: User, name: str, *, start: bool) -> Mission:
    """A mission owned by `owner`, made the way a sync upload makes one; started if `start`."""
    now_ms = int(time.time() * 1000)
    with transaction.atomic():
        mission = Mission(
            id=uuid.uuid4(), owner=owner, created_by=owner.public_id, created_at=now_ms
        )
        written = apply_fields(mission, {"name": name, "updated_at": now_ms}, now_ms)
        mission.save(force_insert=True)
        MissionMember.objects.create(mission=mission, user=owner)
        columns = events.changed(written)
        events.record(
            mission,
            owner,
            subject=events.MISSION,
            subject_id=mission.pk,
            action=events.CREATED,
            occurred_at=now_ms,
            fields=columns,
            values=events.snapshot(mission, columns),
            subject_name=mission.name,
        )
        if start:
            ensure_test_plan(owner)
            mission = start_mission(owner, mission.pk)
    return mission


def reset_user(user: User) -> None:
    """Put `user` back to a clean state for the next test run. Idempotent.

    Their missions go completely (the owner's delete, then any soft-deleted remains, so no
    30-day departing rows are left; the mission's deleted-row entry tells devices to drop it).
    They leave everyone else's missions without a departure (live position cleared, seats
    recounted), and their invites (sent or received), join requests, test plans and test Op
    Passes go. Store purchases and admin grants stay. Last, they agree to the current Terms and
    Privacy Policy, so a test that published a new version can't leave the next one behind.
    """
    with transaction.atomic():
        for mission in Mission.objects.filter(owner=user):
            if mission.deleted_at is None:
                delete_mission(mission, actor=user)
            Mission.objects.filter(pk=mission.pk).delete()

        memberships = MissionMember.objects.filter(user=user).exclude(mission__owner=user)
        for membership in memberships:
            if membership.state == MissionMember.State.ACTIVE:
                live_hooks.member_left(membership.mission_id, user.public_id)
            membership.delete()
            players_changed(membership.mission_id)

        MissionDeparture.objects.filter(user=user).delete()
        MissionInvite.objects.filter(Q(invited_user=user) | Q(invited_by=user)).delete()
        MissionJoinRequest.objects.filter(user=user).delete()
        # Deleted one by one (queryset delete sends post_delete), so cover is recomputed.
        Subscription.objects.filter(user=user, source=Subscription.Source.DEV).delete()

        if needs_terms(user):
            record_agreement(user, *current_versions())

        # The site-wide hosted-missions limit a flow may have lowered (test-setup/limits/).
        set_max_hosted_missions(DEFAULT_MAX_HOSTED_MISSIONS)


def publish_next(kinds: list[str]) -> dict[str, date]:
    """Publish a copy of each kind's current document with a later version (today, or the day
    after the current one if that is not earlier), so everyone is behind on it until they agree."""
    versions = {}
    with transaction.atomic():
        for kind in kinds:
            current = LegalDocument.objects.current(kind)
            version = max(timezone.localdate(), current.version + timedelta(days=1))
            document = LegalDocument.objects.create(
                kind=kind, version=version, title=current.title, body=current.body
            )
            document.publish()
            versions[kind] = version
    return versions


def purge_account(email: str) -> None:
    """Delete the account with this email completely, whatever its state (as the admin's
    Delete now does). Nothing to do if there is none."""
    user = User.objects.filter(email=email).first()
    if user is not None:
        purge(user)


def fresh_account(
    email: str, password: str, *, confirmed: bool, callsign: str, agreed: bool = True
) -> User:
    """A brand-new account for this email (any old one purged first): the password given,
    confirmed or not, and agreed to the current Terms and Privacy Policy unless `agreed` is
    False (as an account made in the admin is)."""
    purge_account(email)
    user = User.objects.create_user(
        email,
        password,
        email_confirmed_at=timezone.now() if confirmed else None,
        preferred_callsign=callsign,
    )
    if agreed:
        record_agreement(user, *current_versions())
    return user


def swap_code(user: User, purpose: str) -> str | None:
    """Give the user's newest unused code for `purpose` a new value and return it (None if
    there is none). Only the hash changes: no new row, so expiry, attempts and the send
    limits stay as the app's request left them. The emailed code stops working."""
    with transaction.atomic():
        record = (
            EmailCode.objects.select_for_update()
            .filter(user=user, purpose=purpose, used_at__isnull=True)
            .order_by("-created_at")
            .first()
        )
        if record is None:
            return None
        code = f"{secrets.randbelow(10**6):06d}"
        record.code_hash = _hash(user, purpose, code)
        record.save(update_fields=["code_hash"])
    return code


def set_max_hosted_missions(limit: int) -> None:
    """The site-wide hosted-missions limit (SiteSettings), for a flow that tries reaching it."""
    site = SiteSettings.objects.filter(pk=1).first() or SiteSettings(pk=1)
    if site.max_hosted_missions != limit:
        site.max_hosted_missions = limit
        site.save()


def end_passes_in_use(user: User, seconds: int = 0) -> None:
    """The user's test Op Passes in use end `seconds` from now (now by default), as if their
    hours ran out then; unused ones stay. A few seconds ahead lets the mission stop at the
    pass's own end, as a pass running out does."""
    now = timezone.now()
    Subscription.objects.filter(
        user=user,
        kind=Subscription.Kind.OP_PASS,
        source=Subscription.Source.DEV,
        mission__isnull=False,
        expires_at__gt=now,
    ).update(expires_at=now + timedelta(seconds=seconds))


def agreements_to_current(user: User) -> int:
    """How many times the user agreed to the current Terms version."""
    versions = current_versions()
    if versions is None:
        return 0
    return TermsAcceptance.objects.filter(user=user, terms=versions[0]).count()


def quiet_join_request(user: User, mission_id) -> MissionJoinRequest | None:
    """`user` asks to join the mission without telling anyone: made with bulk_create, which sends
    no post_save, so no inbox stamp moves and only a fetch of the lists (Android's pull to
    refresh on Team) shows it. None when the mission doesn't exist; ValueError when `user` is
    already in it or has asked."""
    mission = Mission.objects.filter(pk=mission_id, deleted_at__isnull=True).first()
    if mission is None:
        return None
    if MissionMember.objects.filter(mission=mission, user=user).exists():
        raise ValueError("already_member")
    if MissionJoinRequest.objects.filter(mission=mission, user=user).exists():
        raise ValueError("already_asked")
    (made,) = MissionJoinRequest.objects.bulk_create(
        [MissionJoinRequest(mission=mission, user=user)]
    )
    return made
