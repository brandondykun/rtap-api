# Missions follow-ups — design

Small server fixes left over from missions (`2026-11-17-missions-design.md`), done before the app starts using
the API. No change to the API contract.

## Why

The missions rule above all others is that user data is never silently lost or silently changed. A few gaps were
parked during the missions build; this closes them while the server is still the only thing using the code.

## Goals

1. **Deletes stay final.** A PUT for a row that was deleted never brings it back.
2. **Resolving stored uploads in the admin needs edit permission**, not just view.
3. **Small parked items:**
   1. Correct the spec's single-op 413 sentence.
   2. Show the link alias table in the admin.
   3. When the owner's other phone deletes a child row in a mission the owner already deleted, set it aside
      instead of refusing the whole batch.
   4. When two uploads create the same row at once, apply the second one as an edit instead of failing with a 500.

**Non-goals:**
- Restoring deleted rows from the admin.
- Any change in `map/`.

**Anti-goal:** a fix that makes a deleted item reappear on anyone's map.

## Decisions (the user's)

- **The delete wins.** An edit (PUT or PATCH) that arrives for a row someone already deleted is set aside with
  reason `row_deleted`:
  - it is stored on the server (`SetAsideOperation`);
  - the device is told;
  - the batch otherwise applies.

  PATCH already works this way; PUT now matches.
- **Approach A:** one shared deleted-ids table.
- **Keep it small, both ways:**
  - a fully deleted mission keeps one entry, not one per row;
  - a daily job clears entries older than a limit set in site settings, default 365 days.

  Storage matters, but not at the cost of safety where it counts.

## Approaches

| | Approach | Verdict |
|---|---|---|
| **A** | **Shared deleted-ids table** (picked). One small table, filled automatically on every delete; an upload PUT checks it before creating a row. | One lookup per new row; nothing else changes. |
| B | Soft delete: a `deleted_at` column on every table. | Rejected. Deleted rows stay in Postgres forever, and every query, sync rule and admin page must remember to skip them. |
| C | Use the mission event log's `deleted` events. | Rejected. A fully deleted mission takes its log with it, so missions themselves couldn't be protected. It also ties data safety to a display feature. |

## Design

### Deleted ids (`missions_deleted_rows`, model `DeletedRow`)

**Columns:**
- `id` — UUID primary key: the deleted row's id. Client UUIDv4s are unique across tables.
- `table` — `missions`, `map_items`, `overlays`, `map_item_overlays` or `map_item_overlay_aliases`.
- `mission_id` — plain UUID, not a foreign key, so it survives the mission.
- `deleted_at` — server time.

**Filled by `post_delete` signals** on `Mission`, `MapItem`, `Overlay`, `MapItemOverlay` and
`MapItemOverlayAlias`. Signals catch every path:
- upload DELETEs;
- cascades (an item taking its links, a fully deleted mission taking all its rows);
- account purge;
- admin user deletion.

Django runs model cascades per object when signals are connected, so cascaded rows are recorded too.

**Write rule:** use insert-or-ignore, so a second delete of the same id is harmless.

**When it's checked:** before a PUT creates a row, in both `MissionHandler.put` and `ChildHandler.put`, and for a
link PUT whose id is a deleted alias.
- If the id is there, validate the data, then set the operation aside: `row_deleted`, with the mission id from the
  deleted row.
- Order of checks for a missing row: the cross-mission move check comes first, then departing
  (`mission_departing`), then membership of a live mission (the claimed mission exists, isn't deleted and the user
  isn't an active member → forbidden, so a deleted id is never revealed to an outsider), then the new deleted-ids
  check (`row_deleted`), then mission deleted/missing (`mission_deleted`), then the member's create. The owner of a
  soft-deleted mission is handled as before.

**Soft-deleted missions are not recorded.** A mission that is only soft deleted (members still departing) isn't
deleted yet; its owner's edits are already set aside as `mission_deleted`. It is recorded when its row is finally
removed.

**Admin:** read-only list (id, table, mission id, deleted at), searchable by id and mission id.

**Indexes:** the primary key and `mission_id`. No index on `deleted_at`: the daily clear can scan a table this
small.

### Keeping the table small

Each entry costs about 150 bytes with its indexes. That's roughly 7 MB a month if 500 sharing users each delete 100
things. Two cleanups keep it to about a year of individual deletes.

1. **One entry per fully deleted mission.**
   - When a mission row is finally removed, its own cascade records nothing for its items, overlays, links and
     aliases: a `pre_delete` receiver marks the mission (with the delete's origin, so the mark is honoured only
     by that same delete and cleared in the mission's `post_delete`), keeping a large mission's delete to a fixed
     number of queries. Entries for rows deleted one by one earlier are deleted. The mission's own entry is kept.
   - That loses no safety: an upload for a row in a mission that's gone is already set aside as `mission_deleted`,
     and the mission's own entry stops a PUT from recreating the mission.
   - While the mission is alive, rows deleted one by one keep their entries until the time limit below.
2. **Clear entries past a time limit.**
   - New site setting `deleted_ids_retention_days`, default **365**, at least **180** (my call: the session
     inactivity limit, so a phone whose session is still alive is always covered).
   - New management command `prune_deleted_rows` deletes entries whose `deleted_at` is older than the limit and
     prints how many.
   - It runs in the existing daily scheduled job (`purge-deleted-accounts` in `.do/app.yaml`, name unchanged) after
     the account purge. Both run every day; either failing marks the job failed; one failing doesn't stop the other.
   - **The accepted risk:** a phone that keeps an unsent edit while offline for longer than the limit can bring
     that row back when it reconnects, with the user's edit. Nothing is lost.

### Resolve permission

- `mark_resolved` / `mark_unresolved` on `RefusedUpload` and `SetAsideOperation` require a new `resolve` action
  permission.
- It is true when the staff user has the model's `change` permission (`missions.change_refusedupload` /
  `missions.change_setasideoperation`; superusers always do).
- The pages themselves stay read-only.

### Small items

1. **Spec sentence:** a single operation over `max_upload_bytes` gets `422 operation_too_large` (stored), not 413.
   Only a body over the 20 MiB hard limit gets 413, and only a broken client sends one. Fix the "What the sync
   project must do" bullet to say so.
2. **Link aliases in the admin:** read-only list of alias id → link, like the other mission models.
3. **Owner's other-phone child DELETE on their soft-deleted mission:** set aside as `mission_deleted` (the same as
   their PUT/PATCH), instead of refusing the batch as forbidden.
4. **Concurrent creates of the same id:**
   - the create of a mission, child row or link alias runs in a savepoint;
   - on an integrity error for that id, the savepoint is rolled back and the operation is re-applied as an edit
     of the now-existing row (latest edit wins, field by field).

   A second conflict is an ordinary error.

## Tests the change must have

- Deleted, then retried:
  - a PUT for a deleted map item, overlay, link and mission is set aside as `row_deleted`;
  - the row stays deleted;
  - other operations in the batch still apply.
- A cascaded deletion is recorded: delete an item and its links' ids are recorded; fully delete a mission and its
  own entry covers all its rows; purge an account and its owned missions are recorded.
- A departing member's PUT of a deleted row still gets `mission_departing`.
- A soft-deleted mission is not recorded until it is finally removed.
- A fully deleted mission leaves exactly one entry (its own), including entries for rows deleted one by one before
  it.
- `prune_deleted_rows` removes entries older than the limit and keeps newer ones. A PUT for a pruned id is
  accepted as a create.
- Site settings refuse a retention below 180 days.
- View-only staff can't resolve; staff with change permission can.
- The owner's second-device child DELETE on their soft-deleted mission is set aside and the rest of the batch
  applies.
- A create that hits an existing id (simulated race) is applied as an edit, not a 500.

## Left to the builder

- Signal module layout.
- Migration naming (the migration is additive: one new table).
- How the race test simulates the concurrent insert.
