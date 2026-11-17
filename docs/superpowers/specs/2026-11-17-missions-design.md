# Missions, membership and the sync upload endpoint — design

Date: 2026-11-17. Status: draft for approval.

## Why

rtap works fully offline, and a mission lives only on the device today. The paid feature is sharing: several people
working in the same mission. This step builds the server side of that: the missions and their map data in Postgres,
who belongs to which mission, how people get invited, and the endpoint that receives the app's offline changes. When
PowerSync goes in afterwards it should be mostly configuration: it streams these tables from Postgres to the devices,
and the app's upload queue already has an endpoint to go to.

Signing in syncs **all** of a user's missions, not just shared ones (decided 2026-11-08). The subscription is only for
sharing.

## How sharing works for the user (decided by the user)

- A user creates a mission (offline, on the device). They are its **owner**.
- They look up another user by public ID (the existing exact-match lookup) and **invite** them.
- The invited user sees the pending invite and **accepts or declines** it. Nobody is added to a mission without
  accepting.
- Once in, a **member can do anything in the mission** — add, edit, delete items and overlays — and can **invite other
  users** too.
- **Only the owner** can rename the mission or delete it.

## Goals

- Postgres tables for the app's four shared tables — `missions`, `map_items`, `overlays`, `map_item_overlays` — with
  the same ids, names and column meanings as the device, so PowerSync can stream them without reshaping.
- Mission membership (owner and members) and invites with accept/decline.
- Plain endpoints for the sharing flow: invite, list my invites, accept, decline, cancel, list members, leave, remove a
  member.
- One upload endpoint that takes a batch of offline changes (PowerSync's create/update/delete operations), checks each
  against the rules above, and applies the batch all-or-nothing.
- Everything gated to confirmed accounts, plus a sharing permission that is the single place a subscription check goes
  later.
- The missions, members and invites visible and fixable in the unfold admin.
- Accurate OpenAPI schema for every endpoint, as for accounts.

## Non-goals (this step)

- Running or configuring the PowerSync service, its sync rules, or Postgres replication settings.
- Any change to the mobile app (it keeps writing locally; switching tables to synced and calling these endpoints is the
  sync project).
- Subscriptions and payments (the permission exists and always allows).
- Per-mission callsigns, roles beyond owner/member, transferring ownership, invite links or codes.
- Orders, messages, live location.

## Anti-goals

- Anyone reading or writing a mission they are not a member of, by any path (REST endpoints or upload).
- A member renaming or deleting a mission, or moving an item/overlay into another mission.
- Being added to a mission without accepting an invite.
- One bad operation leaving the server half-applied: a batch is applied fully or not at all.
- An upload that can never succeed blocking a device's queue forever (the client must be told clearly to drop it).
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
- A newer app version may write item `kind`s this server version doesn't know. The device already ignores unknown
  kinds when drawing; the server must store them, not reject them.
- Deleting a mission on the device deletes its items, overlays and overlay links in one transaction
  (`map/src/features/missions/commands.ts`). The server must accept the same shape.

## Approaches considered

- **A. Everything sync needs except the PowerSync service (chosen).** Shared tables, members and invites, plain
  endpoints for sharing, and one batch upload endpoint. The most work now, but nothing is rebuilt when PowerSync goes in,
  and offline actions stay all-or-nothing.
- **B. Sharing only.** Missions, members and invites with plain create/rename/delete endpoints; map data and upload
  later. Rejected: missions are created offline and reach the server through the upload queue anyway, so those mission
  endpoints would be thrown away.
- **C. Plain endpoints for every table.** The app's uploader calls one endpoint per change. Rejected: one offline action
  (deleting a mission with its items) becomes many requests that can fail partway and leave the server half-done.

## Design

### Data

A new Django app, `missions/`.

**Shared tables** (Postgres table names and column names match the device exactly, so sync rules are plain
`SELECT`s; my call):

- `missions`: `id` UUID (client), `name`, `owner` (FK user), `created_by`, `created_at`, `updated_at`.
- `map_items`, `overlays`, `map_item_overlays`: the device columns. `mission_id` is a real FK to `missions` with
  cascade delete; `map_item_overlays.map_item_id` and `overlay_id` are FKs with cascade delete too.
- `created_by` / `updated_by` are **set by the server** to the authenticated user's **public ID** on every write; client
  values are ignored (today the device fills them with a device id). They are plain text, not foreign keys (my call):
  these columns stream to every member, and other users are only ever shown by public ID, never by internal id. Public
  IDs are never reused (retired on purge), so a purged user's edits stay in the mission pointing at nobody.
- `created_at` / `updated_at` stay client milliseconds (bigint), as the device sends them — the device uses them for
  ordering and display. My call; the server can add its own `server_updated_at` if the builder needs one.
- `geometry` and `style` are stored as text, round-tripped byte-for-byte; the upload checks they parse as JSON.
- `kind` is free text (bounded length), not a choice list.

**Membership and invites:**

- `mission_members`: `mission`, `user`, `joined_at`; unique `(mission, user)`. The owner has a member row too, created
  with the mission, so "who may see this mission" is always one table. The owner is `missions.owner`.
- `mission_invites`: `id`, `mission`, `invited_user`, `invited_by`, `created_at`; unique `(mission, invited_user)`. Only
  pending invites are stored: accepting creates the member row and deletes the invite; declining or cancelling deletes
  it.

### Who may do what

| Action | Who |
|---|---|
| Create a mission (upload) | any confirmed user; they become owner |
| Rename, delete a mission | owner |
| Create, edit, delete items, overlays, overlay links | any member |
| Invite a user | any member |
| Cancel a pending invite | the member who sent it, or the owner |
| Accept / decline an invite | the invited user |
| List members | any member |
| Leave | any member except the owner |
| Remove a member | owner |

Every endpoint needs a confirmed account (`IsEmailConfirmed`). Inviting and accepting also need `CanShare`, a new
permission that always allows for now and is where the subscription check goes later. Only members ever see a mission;
a non-member gets 404, not 403, so mission ids can't be probed.

The owner can't leave (they delete the mission instead; ownership transfer is later). A user can't be invited to a
mission they're already in. When a member leaves or is removed, their items stay in the mission; their pending invites
to others stay too (my call).

### Endpoints (all under `/api/v1/`)

- `POST missions/{id}/invites/` — body `{public_id}`. Errors with stable codes: user not found, already a member,
  already invited, inviting yourself.
- `GET missions/{id}/invites/` — the mission's pending invites (members only).
- `DELETE missions/{id}/invites/{invite_id}/` — cancel.
- `GET invites/` — my pending invites, each with the mission name, member count and who invited me (public ID and
  preferred callsign).
- `POST invites/{invite_id}/accept/` and `POST invites/{invite_id}/decline/`.
- `GET missions/{id}/members/` — public ID, preferred callsign, joined date, whether owner.
- `DELETE missions/{id}/members/{public_id}/` — remove (owner), or leave (your own public ID).
- `POST sync/upload/` — below.

Mission create, rename and delete have no REST endpoints: they arrive through upload, the same as on the device.

### The upload endpoint

The app's PowerSync connector sends one local transaction at a time. Body:

```json
{ "operations": [ { "op": "PUT" | "PATCH" | "DELETE", "type": "<table>", "id": "<uuid>", "data": { ... } } ] }
```

- `type` is one of the four shared tables. `PUT` creates or fully replaces a row, `PATCH` sets the given columns,
  `DELETE` removes it.
- The whole batch runs in one database transaction, in order. Each operation is checked against the table above before
  it is applied.
- **Idempotent**, because a device retries after a lost response: `PUT` of a row that exists (and the user may write)
  replaces it; `DELETE` of a row that's already gone succeeds; `PATCH` of a row that's gone is skipped (someone deleted
  it).
- Rules enforced per operation: the user must be a member of the row's mission; only the owner may change a mission's
  `name` or delete it; a `PUT` of a mission id that already exists with another owner is refused; `mission_id` of an item,
  overlay or link can't change; a link's item and overlay must be in the link's mission. Deleting a mission cascades to
  everything in it, members and invites included.
- **Responses.** Success: `200` with an empty body. A batch that can never succeed (forbidden, invalid data, unknown
  table): `422` with `code` and `data: {"index": <operation index>}`, and **nothing is applied**. The app drops that
  transaction, and its local copy is corrected on the next sync. Anything else (5xx, network): the app retries.
  Throttling: `429`, retried later.
- Conflicts: last write wins in the order uploads arrive (PowerSync's default model).

**What the server validates, and what it doesn't (my call).** A `422` throws away the user's whole local
transaction, so the server refuses only what is unsafe or unreadable, never what two members could innocently create
offline at the same time:

- Refused: anything breaking the permission rules above; wrong types; ids that aren't UUIDs; `geometry` / `style`
  that don't parse as JSON; text over generous length bounds; a missing required column on `PUT`.
- Accepted as-is: duplicate overlay names in a mission (two members offline can each make "Phase 1"; both stay and
  people can rename one), unknown `kind`s and `sidc`s (newer app versions), and coordinates or ranges the device would
  reject. The device keeps enforcing its own rules for its own edits.
- An item–overlay link that duplicates an existing pair under a different id is accepted and **not stored** (the
  existing link already says the same thing); `(map_item, overlay)` is unique on the server. Deleting the dropped
  link's id later is the usual already-gone success.

**First sign-in.** Turning on sync copies each existing local mission into the synced tables, so its first upload can
be a whole mission in one transaction. The batch caps must fit that: at least 10,000 operations and 10 MB (my call;
the builder raises them if measuring a large mission says so). A device signed in to a second account can't upload
missions owned by the first: those `PUT`s are refused (`422`). What the app does with another account's local missions
on sign-out or sign-in belongs to the sync project.

### Account deletion

- Owner's account purged: their missions are deleted (cascade), so members lose them then — not when deletion is
  requested, since the owner can still restore within 30 days.
- Member's account purged: their member rows and invites go; their items stay, still stamped with their retired public
  ID.
- Pending deletion already blocks sign-in, so such accounts can't reach any of this.

### Limits (my calls)

- Invites throttled per user (e.g. 30/hour) on top of the existing per-IP throttles.
- A mission has at most 50 members plus pending invites. Error code when full.
- Upload: caps on operations per batch and on request size (see First sign-in above), to stop abuse without
  refusing any real transaction.

### Admin

Missions in the unfold admin hub: list with owner, member count and item count; search by name, id and owner email or
public ID; member and invite inlines; a mission's map data read-only. The dashboard gets mission and invite counts.

## Left to the builder

- Exact serializer and view structure, URL names, throttle classes, error code names (following the accounts style).
- Whether `PUT` validation reuses DRF serializers per table or a lighter per-table validator.
- Locking: how concurrent uploads to the same mission avoid races (e.g. lock the mission row for operations touching it).
- The schema for the upload body (a discriminated union per table is preferred, so `map/` gets real types).
- Check, and record in the plan's notes, whether the DigitalOcean managed Postgres allows `wal_level = logical` (needed
  by PowerSync next). It does not block this work.
