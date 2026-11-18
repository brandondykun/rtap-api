# Missions Follow-ups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deletes stay final against late or retried PUTs (with a self-cleaning deleted-ids table), resolving stored
uploads needs edit permission, and four small parked fixes land.

**Architecture:**
- A `DeletedRow` table is filled by `post_delete` signals on the shared models. It is collapsed to one entry when a
  mission is finally removed, and pruned daily past a site-settings limit.
- The upload handlers check it before a PUT creates a row, and set the operation aside as `row_deleted`.
- No API contract change.

**Tech Stack:** Django 6, DRF 3.18, django-unfold admin, pytest-django, uv.

**Spec:** `docs/superpowers/specs/2026-11-17-missions-follow-ups-design.md` (and the parent
`docs/superpowers/specs/2026-11-17-missions-design.md`).

## Global Constraints

- **Commits:** never add Co-Authored-By or any other trailer.
- **Migrations are additive:** one new table in `missions`, one new column with a default in `core`.
- **Before declaring any task done**, all of these must pass:
  - `uv run ruff check .`
  - `uv run ruff format --check .`
  - `uv run python manage.py makemigrations --check --dry-run`
  - `uv run pytest`

  Set these env vars when running manage.py outside pytest: `DJANGO_SECRET_KEY=test-secret-key DJANGO_DEBUG=false
  CACHE_URL=locmem:// JWT_ALLOW_DEV_KEY=true`.
- **Set-aside reason** for a PUT of a deleted id is `row_deleted` (already in `SET_ASIDE_REASONS`). Its mission id
  is the deleted row's `mission_id`.
- **Check order** for a PUT whose row doesn't exist:
  1. cross-mission move;
  2. departing → `mission_departing`;
  3. the claimed mission exists, is live and the user isn't an active member → forbidden (a deleted id is never
     revealed to someone outside the live mission);
  4. deleted id → `row_deleted`;
  5. mission missing or soft deleted → `mission_deleted` (the owner of a soft-deleted mission is unchanged);
  6. (member) create.
- **Retention:** `deleted_ids_retention_days` defaults to 365, minimum 180.
- **Never lose data:** every set-aside is stored via `Context.set_aside_operation`.

## Review Focus

- **DELETE then PUT of the same id in one batch:** the PUT is set aside (`row_deleted`), because the signal's insert
  is visible inside the same transaction.
- **A batch refused after a DELETE** (422): the `DeletedRow` insert rolls back with the batch, so a later retry can
  still apply the DELETE.
- **A mission finally removed by the `drop_empty_deleted_mission` signal** (last departing member purged) or by the
  last `acknowledge_departure`: it collapses to one entry just like an upload DELETE of a lone owner's mission.
- **A PUT of a link's alias id after the link was deleted:** the alias row cascades away, but its id is recorded,
  so the PUT is set aside instead of creating a new link.
- **Pruning at the boundary:** an entry exactly `retention_days` old is kept; older is removed.

---

### Task 1: Deleted-ids table, its signals, its admin, and the alias admin

**Files:**
- Create: `missions/deleted_rows.py`
- Modify: `missions/models.py`, `missions/signals.py`, `missions/admin.py`
- Create: `missions/migrations/0004_deleted_rows.py` (generated)
- Test: `missions/tests/test_deleted_rows.py`, `missions/tests/test_admin.py`

**Interfaces:**
- Produces:
  - `DeletedRow` model in `missions/models.py`, `db_table = "missions_deleted_rows"`:
    - `id` UUIDField primary key, not auto;
    - `table` CharField(max_length=32);
    - `mission_id` UUIDField with `db_index=True`;
    - `deleted_at` DateTimeField with `default=timezone.now`.
  - In `missions/deleted_rows.py`:
    - `TABLES = {Mission: "missions", MapItem: "map_items", Overlay: "overlays", MapItemOverlay:
      "map_item_overlays", MapItemOverlayAlias: "map_item_overlay_aliases"}`;
    - `record(table: str, id, mission_id) -> None` — insert-or-ignore (`bulk_create(..., ignore_conflicts=True)`);
    - `collapse_mission(mission_id) -> None` — delete every entry with that `mission_id` except the mission's own;
    - `find(id) -> DeletedRow | None`.

- [ ] **Step 1: Write the failing tests** in `missions/tests/test_deleted_rows.py`, using the `conftest` helpers:
  - `test_upload_delete_records_item` — the owner DELETEs a map item through `upload`. Expect
    `DeletedRow(id=item.id)` with `table == "map_items"` and `mission_id == mission.id`.
  - `test_item_delete_records_cascaded_links` — delete an item with two links. Both link ids are recorded as
    `map_item_overlays`.
  - `test_alias_recorded_when_link_deleted` — a link with an alias. Delete the link; the alias id is recorded as
    `map_item_overlay_aliases`.
  - `test_soft_deleted_mission_not_recorded` — `end_mission` with a departing member left. No entry for the mission
    or its items.
  - `test_fully_deleted_mission_collapses_to_one_entry`:
    - delete an item first (recorded);
    - then hard-delete the mission (`Mission.objects.filter(pk=...).delete()`);
    - `DeletedRow.objects.filter(mission_id=mission.id)` holds exactly one row: `id == mission.id`,
      `table == "missions"`.
  - `test_last_departure_ack_records_mission` — a soft-deleted mission whose last departing member acknowledges.
    Exactly one entry, for the mission.
  - `test_account_purge_records_owned_missions` — the owner alone in a mission, `user.delete()`. One entry, for
    the mission.
  - `test_record_twice_is_harmless` — `record("map_items", x, m)` twice. One row.
  - `test_refused_batch_rolls_back_entry` — one batch: a valid DELETE of an item, then an operation refused with
    422. No `DeletedRow` for the item, and the item still exists.

- [ ] **Step 2: Run them to see them fail.** `uv run pytest missions/tests/test_deleted_rows.py -v` — FAIL
  (`DeletedRow` doesn't exist).

- [ ] **Step 3: Implement.**
  - Add the model, then `makemigrations missions --name deleted_rows`.
  - Write `missions/deleted_rows.py` with the interface above.
  - In `missions/signals.py`, add one `post_delete` receiver per model in `TABLES` (`dispatch_uid`s
    `missions_record_<table>`) calling `record(...)`. An alias's mission id is `instance.link.mission_id`; read it
    via `MapItemOverlay.objects.filter(pk=instance.link_id).values_list("mission_id", flat=True).first()`, because
    the link may already be gone in a cascade. Skip recording if it's None.
  - The `Mission` receiver calls `collapse_mission(instance.pk)` and then `record("missions", ...)`. Django's
    collector sends children's `post_delete` before the parent's, so the collapse also removes the cascade's
    entries.

- [ ] **Step 4: Admin.**
  - Register `DeletedRow` as a `ReadOnlyAdmin`: `list_display = ("id", "table", "mission_id", "deleted_at")`,
    `list_filter = ("table",)`, `search_fields = ("id", "mission_id")`, `ordering = ("-deleted_at",)`.
  - Register `MapItemOverlayAlias` as a `ReadOnlyAdmin`: `list_display = ("id", "link")`,
    `search_fields = ("id", "link__id")`, `list_select_related = ("link",)`.
  - In `test_admin.py`, add `test_deleted_rows_and_aliases_changelists_load` (both changelists 200 for the admin
    client), and assert their add URLs return 403.
  - The existing test that checks every missions model is read-only must still pass with the two new models.
    Extend its model list if it enumerates them.

- [ ] **Step 5: Run.** `uv run pytest missions -q` — PASS. Then run the global checks.

- [ ] **Step 6: Commit.** `git commit -m "feat(missions): record deleted row ids"`

---

### Task 2: Uploads respect deleted ids, and two upload fixes

**Files:**
- Modify: `missions/upload.py`
- Test: `missions/tests/test_upload_map_data.py`, `missions/tests/test_upload_missions.py`

**Interfaces:**
- Consumes: `deleted_rows.find(id)` from Task 1.
- `ChildHandler.put` and `MissionHandler.put` keep their signatures.

- [ ] **Step 1: Write the failing tests.**
  - In `test_upload_map_data.py`:
    - `test_put_of_deleted_item_is_set_aside`:
      - member B DELETEs an item; then A uploads a PUT of the same id plus a PUT of a new overlay;
      - expect 200 with `set_aside == [{"index": 0, "reason": "row_deleted"}]`;
      - the item doesn't exist, and the overlay does;
      - a `SetAsideOperation` with `reason="row_deleted"` and `mission_id == mission.id`.
    - `test_put_of_deleted_overlay_and_link_are_set_aside` — the same for an overlay id and a link id.
    - `test_put_of_deleted_alias_id_is_set_aside` — link L plus alias id X; DELETE L; PUT X (same pair). Set aside
      `row_deleted`, and no link exists.
    - `test_delete_then_put_same_batch` — one batch `[DELETE item, PUT item]`. The PUT is set aside `row_deleted`,
      and the item is gone.
    - `test_departing_put_of_deleted_row_gets_mission_departing`:
      - B's item is deleted;
      - B is then removed (keep copy);
      - B PUTs the item;
      - expect 422 `mission_departing`.
    - `test_owner_other_device_child_delete_on_soft_deleted_mission_is_set_aside`:
      - the owner ends the mission while a member is departing;
      - the owner uploads `[DELETE item, PATCH another item]`;
      - expect 200 with both set aside `mission_deleted`;
      - the items still exist.
    - `test_concurrent_create_applies_as_edit`:
      - monkeypatch `MapItemHandler._locked` to return `(None, None)` on its first call;
      - the item already exists with name "Old" and an older `updated_at`;
      - PUT it with name "New" and a newer `updated_at`;
      - expect 200, the name is "New", and the item count is unchanged.
    - `test_pruned_id_put_creates` — a `DeletedRow` deleted by hand, then a PUT of the id creates the row (this
      documents the accepted risk).
  - In `test_upload_missions.py`:
    - `test_put_of_fully_deleted_mission_is_set_aside` — a lone owner DELETEs the mission, then PUTs it again.
      Set aside `row_deleted`, and no mission exists.
    - `test_concurrent_mission_create_applies_as_edit` — the same race simulation, via `lock_mission` returning
      None once.

- [ ] **Step 2: Run them to see them fail.** `uv run pytest missions/tests/test_upload_map_data.py
  missions/tests/test_upload_missions.py -v`.

- [ ] **Step 3: Implement in `missions/upload.py`.**
  - **`ChildHandler.put`**, row-missing path: after the departing check and `validated(...)`, check
    `deleted_rows.find(id)`. If found, call `ctx.set_aside_operation(index, ROW_DELETED, found.mission_id)` and
    return. This comes before the mission-missing check.
  - **Aliases:** `MapItemOverlayHandler` inherits this, so an alias id whose link was deleted is caught too (its
    alias entry is recorded).
  - **`MissionHandler.put`**, `mission is None` path: validate, then the same check, with the mission id being the
    id itself.
  - **`ChildHandler.delete`**:
    - keep the existing `kept_missions` early return first;
    - then, if `is_owner_of_deleted(ctx.user, mission)` and not departing, call
      `ctx.set_aside_operation(index, MISSION_DELETED, mission.pk)` and return, without validation;
    - otherwise continue as today.
  - **Concurrent create:**
    - wrap the insert in `ChildHandler.create`, `MapItemOverlayHandler.create` (both the alias insert and the link
      insert) and the `MissionHandler.put` create in `transaction.atomic()` savepoints;
    - on `IntegrityError`, re-run the operation as `self.put(...)` once, with a flag so a second conflict
      re-raises;
    - the retry finds the row and applies field by field;
    - for a mission, the retry must also not re-create the owner's `MissionMember`.

- [ ] **Step 4: Run.** The same command — PASS. Then the global checks.

- [ ] **Step 5: Commit.** `git commit -m "fix(missions): deletes stay final; owner set-aside on delete; create race"`

---

### Task 3: Retention setting and the daily prune

**Files:**
- Modify: `core/models.py`, `.do/app.yaml`, `missions/deleted_rows.py`, `AGENTS.md`
- Create: `missions/management/__init__.py`, `missions/management/commands/__init__.py`,
  `missions/management/commands/prune_deleted_rows.py`, `core/migrations/0002_deleted_ids_retention_days.py`
  (generated)
- Test: `core/tests/test_site_settings.py`, `missions/tests/test_deleted_rows.py`

**Interfaces:**
- Consumes: `DeletedRow` from Task 1.
- Produces:
  - `SiteSettings.deleted_ids_retention_days` — PositiveIntegerField, default `DEFAULT_DELETED_IDS_RETENTION_DAYS
    = 365`, floor `MIN_DELETED_IDS_RETENTION_DAYS = 180`. Help text: "Days a deleted row's id is kept so a late
    upload can't bring the row back. At least 180."
  - `deleted_rows.prune(retention_days: int) -> int` — deletes entries with
    `deleted_at < now - timedelta(days=retention_days)` and returns the count.

- [ ] **Step 1: Write the failing tests.**
  - In `test_site_settings.py`, add `("deleted_ids_retention_days", 179)` to `test_floors`' parameters, and
    `test_retention_default` (`get_site_settings().deleted_ids_retention_days == 365` with no row).
  - In `test_deleted_rows.py`:
    - `test_prune_removes_only_old_entries` — three entries at 400, 365 (minus one second) and 10 days old;
      `prune(365)` returns 1 and removes only the 400-day one.
    - `test_prune_command_uses_site_setting` — set retention to 200; entries at 250 and 150 days; `call_command(
      "prune_deleted_rows")` leaves only the 150-day one and prints `Pruned 1 deleted ids.`

- [ ] **Step 2: Run them to see them fail.**

- [ ] **Step 3: Implement.**
  - Add the field and its floor in `SiteSettings.clean`, then `makemigrations core --name
    deleted_ids_retention_days`.
  - Write `prune` and the command. The command reads the setting via `get_site_settings()`; help text "Delete
    deleted-row ids older than the site's retention limit."
  - In `.do/app.yaml`, change the `purge-deleted-accounts` job's `run_command` so both commands run every day and
    either failing fails the job:
    `sh -c "python manage.py purge_deleted_accounts; a=$?; python manage.py prune_deleted_rows; b=$?; [ $a -eq 0 ] && [ $b -eq 0 ]"`
    Update the comment above the job: "Daily: purge deleted accounts, then prune old deleted-row ids."
  - In `AGENTS.md`, edit the "Scheduled work" rule to say the daily job also runs `prune_deleted_rows`.

- [ ] **Step 4: Run.** `uv run pytest core missions/tests/test_deleted_rows.py -q` — PASS. Then the global checks.

- [ ] **Step 5: Commit.** `git commit -m "feat(missions): prune deleted ids past the site retention limit"`

---

### Task 4: Resolve permission and the spec correction

**Files:**
- Modify: `missions/admin.py`, `docs/superpowers/specs/2026-11-17-missions-design.md`
- Test: `missions/tests/test_admin.py`

- [ ] **Step 1: Write the failing tests** in `test_admin.py`:
  - `test_view_only_staff_cannot_resolve` — a staff user with only `missions.view_refusedupload` and
    `missions.view_setasideoperation`:
    - posting `mark_resolved` on each changelist leaves `resolved_at` None;
    - the action isn't offered in the changelist's action choices.
  - `test_staff_with_change_permission_can_resolve` — a staff user with the view and change permissions for each
    model can mark resolved.

- [ ] **Step 2: Run them to see them fail.**

- [ ] **Step 3: Implement.**
  - In `ResolvableAdmin`, decorate both actions with `@action(description=..., permissions=["resolve"])`.
  - Add `has_resolve_permission(self, request) -> bool`, returning `request.user.has_perm(f"{opts.app_label}.change_
    {opts.model_name}")`.
  - `has_change_permission` stays False, so the pages stay read-only.

- [ ] **Step 4: Spec correction.**
  - In `docs/superpowers/specs/2026-11-17-missions-design.md`, replace the bullet "A `413` on a batch with a single
    operation is permanent ..." with: a single operation over `max_upload_bytes` gets `422 operation_too_large`
    (stored; drop it and tell the user). Only a body over the 20 MiB hard limit gets `413`, and the app never
    sends one that large.
  - Add one line under that spec's data section pointing to `2026-11-17-missions-follow-ups-design.md` for deleted
    ids.

- [ ] **Step 5: Run.** `uv run pytest missions/tests/test_admin.py -q` — PASS. Then the global checks.

- [ ] **Step 6: Commit.** `git commit -m "fix(missions): resolving stored uploads needs change permission"`
