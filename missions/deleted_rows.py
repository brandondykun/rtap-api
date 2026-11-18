"""Remembers the ids of deleted shared rows so a late upload can't bring them back."""

from datetime import timedelta

from django.utils import timezone

from .models import (
    DeletedRow,
    MapItem,
    MapItemOverlay,
    MapItemOverlayAlias,
    Mission,
    Overlay,
)

TABLES = {
    Mission: "missions",
    MapItem: "map_items",
    Overlay: "overlays",
    MapItemOverlay: "map_item_overlays",
    MapItemOverlayAlias: "map_item_overlay_aliases",
}


def record(table: str, id, mission_id) -> None:
    """Remember a deleted row. Recording the same id twice is harmless."""
    DeletedRow.objects.bulk_create(
        [DeletedRow(id=id, table=table, mission_id=mission_id)], ignore_conflicts=True
    )


def collapse_mission(mission_id) -> None:
    """The mission row is going for good: drop every entry for its rows but its own."""
    DeletedRow.objects.filter(mission_id=mission_id).exclude(pk=mission_id).delete()


def find(id) -> DeletedRow | None:
    return DeletedRow.objects.filter(pk=id).first()


def prune(retention_days: int) -> int:
    """Delete entries older than the retention limit; returns how many went."""
    cutoff = timezone.now() - timedelta(days=retention_days)
    deleted, _ = DeletedRow.objects.filter(deleted_at__lt=cutoff).delete()
    return deleted
