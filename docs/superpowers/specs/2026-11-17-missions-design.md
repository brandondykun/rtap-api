# Missions, membership and the sync upload endpoint — design

Date: 2026-11-17 (revised the same day: never lose user data, keep-local departures, site settings).
Status: draft for approval.

## Why

rtap works fully offline, and a mission lives only on the device today. The paid feature is sharing: several people
working in the same mission. This step builds the server side of that: the missions and their map data in Postgres,
who belongs to which mission, how people get invited and leave, and the endpoint that receives the app's offline
changes. When PowerSync goes in afterwards it should be mostly configuration: it streams these tables from Postgres to
the devices, and the app's upload queue already has an endpoint to go to.

Signing in syncs **all** of a user's missions, not just shared ones (decided 2026-11-08). The subscription is only for
sharing.

## The rule above all others: never lose a user's data (decided by the user)

The user's words: "I never want to lose data. We need to do whatever it takes to not lose user data." Every choice
below is checked against it. Concretely:

- Nothing a device uploads is ever thrown away without a copy: a refused batch is stored on the server first.
- A batch that is too big is split and resent, never discarded.
- Losing access to a shared mission (owner deleted it, or you were removed) leaves you a local copy, unless the owner
  chose a force remove.
- Exception, decided by the user: when two members edit the same field of the same row, the **latest edit wins, field
  by field**, and the older value is not kept. Edits to different fields of the same row are both kept. No change
  history.
- When something isn't allowed, the user is **told why**, and that's all (decided by the user: no "save as my own
  copy" or other reconcile flow for now). The server still keeps a copy of everything it refuses or sets aside, for
  the admin.

## How sharing works for the user (decided by the user)

- A user creates a mission (offline, on the device). They are its **owner**.
- They look up another user by public ID (the existing exact-match lookup) and **invite** them.
- The invited user sees the pending invite and **accepts or declines** it. Nobody is added without accepting.
- Once in, a **member can do anything in the mission** — add, edit, delete items and overlays — and can **invite other
  users** too.
- **Only the owner** can rename the mission or delete it.
- **Owner deletes the mission:** it is deleted on the server, and every member **keeps it locally** as their own
  unshared mission.
- **Owner removes a member**, two ways:
  - **Remove:** sharing stops; the member **keeps the mission locally**.
  - **Force remove:** the mission is **deleted from their device**.
- No ownership transfer.

## Goals

- Postgres tables for the app's four shared tables — `missions`, `map_items`, `overlays`, `map_item_overlays` — with
  the same ids, names and column meanings as the device, so PowerSync can stream them without reshaping.
- Membership (owner and members), invites with accept/decline, leave, remove and force remove, and the
  keep-a-local-copy handoff.
- One upload endpoint that takes a batch of offline changes (PowerSync's create/update/delete operations), checks each
  against the rules, applies the batch all-or-nothing, and keeps a copy of anything it refuses.
- Site settings, editable in the admin without a restart, for limits and throttle rates, and a switch that turns
  sharing off.
- Everything gated to confirmed accounts; a sharing permission that is the single place a subscription check goes later.
- A mission event log, written as changes happen, readable by members and ready to drive alerts later.
- Missions, members, invites, refused uploads and site settings in the unfold admin.
- Accurate OpenAPI schema for every endpoint.

## Non-goals (this step)

- Running or configuring the PowerSync service, its sync rules, or Postgres replication settings.
- Any change to the mobile app. What the app must do is recorded under "What the sync project must do".
- Subscriptions and payments (the permission exists; it checks only the sharing switch).
- Restorable change history (the event log describes changes; it doesn't restore them), alerts and push
  notifications, ownership transfer, per-mission callsigns, roles beyond owner/member, invite links.
- Restoring refused uploads automatically (the admin can see and export them; replaying is by hand).
- Orders, messages, live location.

## Anti-goals

- **Losing user data** in any way other than the agreed "most recent change wins".
- Anyone reading or writing a mission they are not a member of, by any path.
- A member renaming or deleting a mission, or moving an item/overlay into another mission.
- Being added to a mission without accepting an invite.
- One bad operation leaving the server half-applied.
- An upload that can never succeed blocking a device's queue forever.
- Inviting being usable to probe or spam users.
- Hand-written API types drifting from the endpoints.

## Constraints

- Repo rules in `api/AGENTS.md`: `IsAuthenticated` by default, every query scoped to what the user may see,
  client-generated UUIDv4 primary keys accepted as-is, additive migrations, schema-accurate endpoints, shared error format
  `{"code", "detail", "fields"?, "data"?}` from `core/exceptions.py`.
- The device schema (`map/src/lib/db/schema.ts`) is the source of the shared tables' shape:
  - `missions`: `name`, `created_by`, `created_at`, `updated_at`
  - `map_items`: `mission_id`, `kind`, `geometry`, `sidc`, `name`, `notes`, `style`, `elevation_m`, `threat_range_m`,
    `horizontal_range_m`, `vertical_range_ft`, `created_by`, `updated_by`, `created_at`, `updated_at`
  - `overlays`: `mission_id`, `name`, `sort_order`, `created_by`, `created_at`, `updated_at`
  - `map_item_overlays`: `mission_id`, `map_item_id`, `overlay_id`, `created_at`
  - Timestamps are integer milliseconds; ids are UUIDv4 text; `geometry` and `style` are JSON text.
- A newer app version may write item `kind`s this server version doesn't know; the server stores them.
- Deleting a mission on the device deletes its items, overlays and overlay links in one transaction
  (`map/src/features/missions/commands.ts`); members also touch `missions.updated_at` when they change an item
  (`map/src/features/map-items/commands.ts`). The server accepts both.
- PowerSync removes rows from a device as soon as they leave that user's sync data. So a device can only keep a copy
  of a mission if it is told **before** the mission stops syncing to it.

## Approaches considered

- **A. Everything sync needs except the PowerSync service (chosen).** Shared tables, membership, plain endpoints for
  sharing, and one batch upload endpoint. Nothing is rebuilt when PowerSync goes in; offline actions stay
  all-or-nothing.
- **B. Sharing only.** Rejected: missions are created offline and reach the server through the upload queue anyway, so
  mission endpoints would be thrown away.
- **C. Plain endpoints for every table.** Rejected: one offline action becomes many requests that can fail partway.

For keeping a local copy on departure:

- **Departing state with acknowledgement (chosen).** The mission keeps syncing, read-only, to a departing member until
  their device says it has copied it. Safe even for devices offline for weeks.
- **Just tell the device.** Rejected: PowerSync could delete the rows before the device acts on the notice.

For configurable limits:

- **A settings row of our own in the database (chosen).** Typed fields with floors, no dependency, fits the unfold
  admin.
- **django-constance.** Rejected: more general than needed for a handful of typed values with floors.

## Design

### Site settings (`core/`)

A single-row `SiteSettings` model, edited in the admin, read through `core.site_settings.get_site_settings()`, which
caches the row briefly (my call: 30 seconds) and clears the cache on save, so a change reaches every server within
seconds without a restart. A missing row means the defaults.

| Field | Default | Rule |
|---|---|---|
| `sharing_enabled` | true | off: invites can't be sent or accepted (`sharing_disabled`); uploads still work |
| `max_mission_seats` | 50 | members + pending invites; at least 2 |
| `max_upload_operations` | 10,000 | can only be raised above the default |
| `max_upload_bytes` | 10 MB | can only be raised above the default |
| `rate_mission_invite` | 30/hour | DRF rate string |
| `rate_sync_upload` | 600/min | |
| `rate_user_lookup` | 30/min | moved from settings |
| `rate_auth_login` | 10/min | moved from settings |
| `rate_auth_register` | 10/hour | moved from settings |
| `rate_auth_code` | 10/min | moved from settings |
| `rate_auth_refresh` | 60/min | moved from settings |

The throttle class reads its rate from here instead of `DEFAULT_THROTTLE_RATES`. Upload caps can't be lowered
because a cap below a real transaction would make that device split forever for no gain; raising is always safe.

Left in env vars on purpose: token lifetimes, keys, the account deletion window (security and policy, and not
changeable by someone who reaches the admin). Field length bounds stay in code (they're part of the data contract).

### Data (`missions/`)

Deleted ids (so devices learn of deletions) are specified in `2026-11-17-missions-follow-ups-design.md`.

**Shared tables** (Postgres table and column names match the device; my call):

- `missions`: `id` UUID (client), `name`, `owner` (FK user, `SET_NULL`), `deleted_at` (null), `created_by`,
  `created_at`, `updated_at`.
- `map_items`, `overlays`, `map_item_overlays`: the device columns. `mission_id`, `map_item_id`, `overlay_id` are FKs
  with cascade delete.
- `created_by` / `updated_by` are set by the server to the acting user's **public ID**; client values are ignored. Plain
  text, not FKs: these columns stream to every member, and other users are only shown by public ID. Public IDs are
  never reused.
- `created_at` / `updated_at` stay client milliseconds (bigint).
- Each shared table has a server-only `field_times` JSON column (see Conflicts below); sync rules leave it out.
- `geometry` and `style` are stored as text, byte-for-byte; the upload checks they parse as JSON. `kind` is free text.

**Membership:**

- `mission_members`: `mission`, `user`, `joined_at`, `state` (`active` or `departing`), `departure_reason`
  (`removed` or `mission_deleted`, when departing), `departed_at`; unique `(mission, user)`. The owner has an active row
  too.
- `mission_invites`: `id`, `mission`, `invited_user`, `invited_by`, `created_at`; unique `(mission, invited_user)`.
  Only pending invites are stored.

**Refused uploads:** `refused_uploads`: `id`, `user` (FK, cascade), `received_at`, `body` (the raw request body, as
text), `code`, `index` (null when unknown), `detail`, `resolved_at`.

**Set-aside operations:** `set_aside_operations`: `id`, `user` (FK, cascade), `received_at`, `batch_id` (groups one
upload), `mission_id` (no FK; the mission may be gone), `operation` (JSON), `reason`, `resolved_at`.

**Link aliases:** `map_item_overlay_aliases`: `id` (UUID, the device's link id), `link` (FK `map_item_overlays`,
cascade). Server-only, not synced. When two members link the same item and overlay offline under different ids, the
second id is recorded here so operations on it reach the one stored link (see the upload endpoint).

### Departures: losing access without losing data

| What happened | Server | The departing user's device |
|---|---|---|
| Owner **removes** a member | member row → `departing` (`removed`) | keeps receiving the mission, read-only; copies it locally, then acknowledges |
| Owner **force removes** a member | member row deleted at once | the mission stops syncing and PowerSync deletes it from the device |
| Owner **deletes** the mission | mission gets `deleted_at`; every other member → `departing` (`mission_deleted`); pending invites deleted | same as remove |
| Owner's **account is purged** | same as owner deletes the mission | same as remove |
| Member **leaves** | member row deleted at once | the app copies the mission locally *before* calling leave |

- A departing member counts as **not a member** for every permission. Their uploads to that mission are refused, and
  so stored, never lost.
- `POST departures/{mission_id}/ack/` deletes the departing row. When a deleted mission has no departing members left,
  it is deleted for good (cascade). A deleted mission with no other members is deleted for good at once.
- A departing member can be invited again. Accepting turns their row back to `active`; the acknowledgement only ever
  deletes a row that is still `departing`, so a late acknowledgement can't undo the re-join. Departing members don't
  count toward `max_mission_seats`.
- No time limit on departing (my call, from the rule above all others). The admin shows how many departures are
  waiting and since when.
- A deleted mission is invisible everywhere else: 404 on every endpoint, refused in uploads, can't be invited to.
- The local copy is the device's own new mission with **new ids** (the old id belongs to the server's mission, or
  will be refused). That is the sync project's job; recorded below.

### Who may do what

| Action | Who |
|---|---|
| Create a mission (upload) | any confirmed user; they become owner |
| Rename, delete a mission | owner |
| Create, edit, delete items, overlays, overlay links | any active member |
| Invite a user | any active member |
| Cancel a pending invite | the member who sent it, or the owner |
| Accept / decline an invite | the invited user |
| List members | any active member |
| Leave | any active member except the owner |
| Remove or force remove a member | owner |
| Acknowledge a departure | the departing user |

Every endpoint needs a confirmed account (`IsEmailConfirmed`). Inviting and accepting also need `CanShare`, which
refuses when `sharing_enabled` is off and is where the subscription check goes later. A mission the user can't see is
404, never 403. The owner can't leave (they delete the mission instead). When a member leaves or is removed, their
items stay in the mission and their pending invites to others stay.

### Endpoints (all under `/api/v1/`)

- `POST missions/{id}/invites/` — body `{public_id}`. Errors: user not found, already a member, already invited,
  inviting yourself, mission full, sharing disabled.
- `GET missions/{id}/invites/` — the mission's pending invites.
- `DELETE missions/{id}/invites/{invite_id}/` — cancel.
- `GET invites/` — my pending invites, each with the mission name, member count and who invited me (public ID and
  preferred callsign).
- `POST invites/{invite_id}/accept/`, `POST invites/{invite_id}/decline/`.
- `GET missions/{id}/members/` — public ID, preferred callsign, joined date, whether owner. Active members only.
- `POST missions/{id}/leave/`.
- `POST missions/{id}/members/{public_id}/remove/` — body `{force: bool}`, default false.
- `GET departures/` — my departing memberships: mission id, mission name, reason, when.
- `POST departures/{mission_id}/ack/`.
- `POST sync/upload/` — below.

Mission create, rename and delete arrive only through upload, as on the device.

### The upload endpoint

The app's PowerSync connector sends one local transaction at a time. Body:

```json
{ "operations": [ { "op": "PUT" | "PATCH" | "DELETE", "type": "<table>", "id": "<uuid>", "data": { ... } } ] }
```

- `type` is one of the four shared tables. `PUT` creates or fully replaces a row, `PATCH` sets the given columns,
  `DELETE` removes it. Unknown keys in `data` are ignored (newer app versions).
- The whole batch runs in one database transaction, in order; each operation is checked against the rules first.
- **Idempotent**, because a device retries after a lost response: `PUT` of a row that exists (and the user may write)
  replaces it; `DELETE` of a row that's already gone succeeds; `PATCH` of a row that's gone is set aside (below).
- Rules per operation: the user must be an active member of the row's mission; only the owner may change a mission's
  `name` or delete it (members may `PATCH` only `updated_at`; unknown keys are ignored, a known owner-only column is
  refused); a `PUT` of a mission id that already exists with another owner, or is deleted, is refused (except the
  owner's own, set aside below); `mission_id` of an item, overlay or link can't change; a link's item and
  overlay must be in the link's mission.
- Owner `DELETE` of a mission starts the departures above instead of deleting at once (unless no one else is in it).
  The device deletes a mission's links, overlays and items before the mission row in the same transaction, so when a
  batch contains the owner's `DELETE` of a mission that still has other members, the batch's deletes of that
  mission's children are **ignored**: departing members must receive the mission whole to copy it.
- A `PUT` that replaces an existing row keeps its original `created_by` and `created_at`.
- A member's `DELETE` of a mission is refused (`forbidden_operation`). The app should offer "Leave" instead of
  "Delete" on a mission the user doesn't own (sync project).

**Set aside, not refused.** Some operations fail only because another member changed things first. They are not
mistakes, so they must not refuse the whole batch and interrupt the user. Instead each such operation is **set aside**
(stored in `set_aside_operations` with the batch's id, the reason and the operation) and the rest of the batch
applies:

- `PATCH` of a row that is gone, or `PUT` of an item, overlay or link whose mission is gone. (A retry of an
  already-applied batch can land here too; a harmless duplicate.)
- A link whose item or overlay is gone (another member deleted it).
- Any `PUT` or `PATCH` by the owner of a mission they deleted that still waits on departures (their other device, or a
  retry of the batch that deleted it), reason `mission_deleted`. The owner's `DELETE`s stay idempotent.

Reasons (`reason`, an enum in the schema): `row_deleted`, `mission_deleted`, `linked_row_deleted`.

**Duplicate links.** A link `PUT` whose item and overlay are already linked under another id (two members added the
same item to the same overlay offline) stores nothing new and logs nothing; its id is recorded in
`map_item_overlay_aliases`. A later `DELETE` (or `PATCH`) of that id applies to the stored link, so "remove from
overlay" works from either device; the delete is logged once, under the stored link's id. A retried duplicate `PUT`
is a no-op.

The admin shows set-aside operations like refused uploads. Deletes stay final: a later edit to a deleted row does not
bring it back.
- **Responses — three kinds, so the device always knows what to do:**
  - `200`: applied. Body `{"set_aside": [{"index", "reason"}]}` lists any operations set aside, so the device can
    tell the user (for example, "Alex deleted 'Bridge' before your edit arrived").
  - `413 batch_too_large` (over `max_upload_operations` or `max_upload_bytes`): nothing applied, **nothing lost**: the
    device resends the same operations in smaller requests. A split transaction is no longer all-or-nothing; that is
    accepted over losing data.
  - `422` (`forbidden_operation`, `invalid_operation` or `operation_too_large`, with `data.index` when known):
    nothing applied. The batch is **stored in `refused_uploads` before responding** — the raw request body as text, so
    even a body that can't be parsed is kept — and the device drops it and tells the user which change couldn't be
    saved and why. A malformed body (bad JSON, missing `operations`, unknown `op` or `type`) and a single operation
    bigger than `max_upload_bytes` (splitting can't help) are `422` too, never a retry loop.
  - `422 mission_departing`: the user is departing this mission. Stored like any refusal, but the device must
    **first** make its local copy of the mission (which still holds the unsynced edits), then drop the batch and
    acknowledge. This is how a departing member's last offline edits survive in the copy they keep.
  - Anything else (5xx, network, `429`): the device retries.
- Server and proxy request-size limits (including Django's `DATA_UPLOAD_MAX_MEMORY_SIZE`, 2.5 MB by default) must
  allow a body up to `max_upload_bytes` on this endpoint, so a valid batch is never cut off before the view.
- **Conflicts: the latest edit wins, field by field** (decided by the user). Each shared row stores `field_times`, a
  JSON map of column → edit time in ms (server-only; not synced). An operation's edit time is its `data.updated_at`
  (links, which have no `updated_at`, use `created_at`). A `PUT` or `PATCH` writes each column only if its edit time is
  at least that column's stored time; older column values are dropped (the agreed exception, not set aside). Example:
  Sam renames an item offline on Monday, Alex renames it on Wednesday, Sam's upload arrives Friday: the name stays
  Alex's; if Sam changed the notes instead, both changes are kept. My calls: an edit time later than the server's
  clock is clamped to the server's clock (a phone with a clock far in the future can't win forever); an operation
  without `updated_at` uses the server's clock.
- `updated_at` on the row becomes the newest of its column times.

**What the server validates.** A `422` can never be silently harmful now (the batch is kept), but it still interrupts
the user, so the server refuses only what is unsafe or unreadable:

- Refused: permission-rule breaks; wrong types; non-UUID ids; `geometry` / `style` that don't parse as JSON; text over
  generous bounds; a missing required column on `PUT`.
- Accepted: duplicate overlay names (two members offline can each make "Phase 1"), unknown `kind`s and `sidc`s,
  coordinates or ranges the device would reject.
- A link duplicating an existing `(map_item, overlay)` pair under another id is accepted and not stored.
- A link whose item and overlay exist but in a different mission than the link is refused (that is never a race).

### Mission event log

The user wants a log of map changes for three uses: catching up on what changed while away, seeing who did what, and
tracing how the map evolved. Later it will also drive alerts, and the user wants alerts possible for **any kind of
action**, not a fixed list (adding points or units, renaming or moving things are only examples). So:

- **Every action that changes a mission's shared data or membership writes an event. No exceptions.** The log is the
  one complete record an alert rule can match against. All writes go through two choke points (the upload handlers and
  `missions/lifecycle.py` plus the invite views), and a test walks every handler and lifecycle path to prove each one
  logs.
- Events are generic: a `subject` (what kind of thing), an `action` (what happened), the `fields` changed and their new
  `values`. An alert rule later can match any combination: any subject, any action, any field, any value, any actor.
  The snapshots (`subject_name`, `item_kind`, `sidc`) are extra context for display and filtering, not the limit of
  what can be matched.
- `subject` and `action` are open text in the database, with the known values listed in code. Future shared things
  (orders, messages) add new subjects without a schema change.
- Things that are per-device and never shared (hiding an item or overlay on your own phone, camera position) are not
  mission actions, so they are not logged; nobody else can see them happen.

- `mission_events`: `id` (BigAutoField, always increasing — an alert sender later processes "everything after id N"),
  `mission` (FK, cascade), `actor_public_id`, `occurred_at` (the edit time, ms), `received_at`, `subject`
  (`mission`, `map_item`, `overlay`, `map_item_overlay`, `member`, `invite`), `subject_id`, `action`, `fields` (list
  of columns changed), `values` (new values of those columns), `target_public_id` (the other person, for member and
  invite events), and snapshots for display and filtering: `subject_name`, `item_kind`, `sidc`.
- The full list of actions logged today:

  | Subject | Actions |
  |---|---|
  | `mission` | `created`, `updated` (rename), `deleted` |
  | `map_item` | `created`, `updated` (any fields: move = `geometry`, rename = `name`, symbol = `sidc`, ...), `deleted` |
  | `overlay` | `created`, `updated`, `deleted` |
  | `map_item_overlay` | `created` (item added to overlay), `deleted` (removed from overlay) |
  | `invite` | `sent`, `accepted`, `declined`, `cancelled` (also each pending invite to or from a user whose account is purged) |
  | `member` | `joined`, `left`, `removed`, `force_removed`, `account_deleted` (an active member's account purged), `callsign_changed` (old callsign in `subject_name`, new in `values`; added 2026-11-27) |

- Written in the same transaction as the change. Only changes that actually happened are logged: nothing for refused or
  set-aside operations, columns that lost to a newer edit, or a member touching only `updated_at`. An update where no
  column was written logs nothing.
- No "before" values: a row's log starts at its creation with every value, so the previous entry for that row is the
  before.
- Link create/delete are logged as `map_item_overlay` events with the item's name and the overlay's name in
  `subject_name` (e.g. "Bridge → Phase 1"). Links removed by cascade when an item or overlay is deleted are logged as
  `map_item_overlay` `deleted` too (links the batch already deleted aren't logged twice); links that go with a mission
  deleted for good are not (its log goes with it).
- `GET missions/{id}/events/` — active members only; newest first; cursor pagination; filters `after_id` (events
  with a larger id), `since` (ms), `subject_id`, `actor` (public ID). The app's "since I last looked" marker lives on
  the device: it is the newest event id seen, sent back as `after_id` (ids always increase as events are received).
  `since` filters on edit time, which isn't reliable for that (offline edits can arrive later with older times).
- Kept forever (revisit if size matters). A mission deleted for good takes its log with it. A deleted mission waiting
  on departures keeps its log but nobody can read it.
- Not synced to devices (decided by the user: endpoint first). Alerts are a later project; nothing here sends them.

### Account deletion

- Owner's account purged: each of their missions goes through "owner deletes the mission" (members keep copies).
- Member's account purged: their member rows, invites and refused uploads go; their items stay, stamped with their
  retired public ID.

### What the sync project must do (recorded for later, not built here)

- The first sign-in copy of local missions into the synced tables writes in chunks well under the upload caps
  (missions, then overlays, items, links).
- The uploader splits a batch on `413` and resends; on `422` it drops the batch and tells the user what was refused
  and why; on `422 mission_departing` it copies the mission locally first; on `200` with `set_aside` entries it tells
  the user which changes weren't applied and why. No reconcile flow beyond telling the user.
- Send `updated_at` with every edit (the app already does), so field-by-field "latest edit wins" works.
- On a departure, copy the mission locally under new ids as the user's own mission, then acknowledge. Before
  acknowledging, drain this device's upload queue for that mission. Acknowledgements are per user today, so another
  device of the same user that hasn't drained yet has its unsynced edits for the mission stored server-side (refused
  or set aside) rather than in its local copy; a per-device acknowledgement is a later improvement.
- A single operation over `max_upload_bytes` gets `422 operation_too_large` (stored): the device drops it and tells
  the user. Only a body over the 20 MiB hard limit gets `413`, and the app never sends one that large.
- Duplicate links: the server keeps the device's own link id as an alias of the stored link (see the upload
  endpoint), so the device can keep and delete its own id; event-log entries name the stored link's id.
- Before leaving, copy the mission locally, then call leave.
- Sync rules include a mission for active **and departing** members.

### Admin

- Missions: list with owner, state (active/deleted), member count and item count; search by name, id and owner email
  or public ID; member and invite inlines; map data read-only.
- Refused uploads: list by user, code and date; view the JSON; mark resolved.
- Site settings: one page, with each field's floor enforced.
- Dashboard: mission, pending invite, waiting departure and unresolved refused upload counts.

### Safety net

DigitalOcean managed Postgres keeps daily backups with point-in-time recovery for a limited window. The README gets the
restore steps.

## Left to the builder

- Exact serializer and view structure, URL names, error code names (following the accounts style).
- Whether `PUT` validation reuses DRF serializers per table or a lighter per-table validator.
- Locking of concurrent uploads and membership changes on the same mission.
- The schema for the upload body (a discriminated union per table, so `map/` gets real types).
- Check, and record, whether the DigitalOcean managed Postgres allows `wal_level = logical` (needed by PowerSync next).
