# PowerSync (local)

The sync service the app streams mission data from. Config: `service.yaml` (connections, auth) and
`sync-config.yaml` (what each user receives). Deployed (staging and production): PowerSync Cloud (Free and Pro plans), config in `../powersync-cloud/` (its `sync-config.yaml` links to this one), deployed with `../scripts/powersync-cloud.sh`, set up as in `../../docs/deploy.md`; database notes in `../docs/superpowers/notes/2026-11-23-powersync-production.md`.

## Run

`docker compose up --build` starts it with the rest of the stack on http://localhost:8090 (container port 8080).
Before it starts, `powersync-setup` creates the `powersync_storage` database (PowerSync's own state) next to `rtap`
in the same Postgres. Replication reads the publication `powersync`, which migration
`missions/0005_powersync_publication` creates; `db` runs with `wal_level=logical` for it.

`sync-config.yaml` changes are not watched: `docker compose restart powersync`. Healthy logs end with
`Sync config updated` and `Activated new replication stream`; a bad config logs `Sync config parsing failed`
and the service keeps running without syncing.

## Auth

`client_auth` reads the API's keys from `http://web:8080/api/v1/auth/jwks.json` (a plain-http, in-network JWKS URI is
accepted as-is; no extra setting or static keys needed) and accepts only audience `rtap-sync`, the sync pass from
`POST /api/v1/sync/token/`. A normal access token (audience `rtap`) is refused with 401 `PSYNC_S2105`.

## Verify

```bash
# Access token of a confirmed user who is a member of at least one mission:
ACCESS=...
SYNC=$(curl -s -X POST -H "Authorization: Bearer $ACCESS" localhost:8080/api/v1/sync/token/ \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
curl -sN --max-time 5 -X POST localhost:8090/sync/stream \
  -H "Authorization: Token $SYNC" -H 'Content-Type: application/json' \
  -d '{"raw_data":true,"include_checksum":true,"buckets":[],"streams":{"include_defaults":true,"subscriptions":[]}}'
```

The reply is newline-delimited JSON: a `checkpoint` with a `my_missions` bucket per mission, `data` lines whose
`object_type` is `synced_missions` / `synced_map_items` / `synced_overlays` / `synced_map_item_overlays` / `synced_mission_events`, then
`checkpoint_complete`.

## Mission events

`mission_events` joins the publication in `missions/0007_powersync_publication_events` and syncs as
`synced_mission_events`. Its `id` is a bigint, and PowerSync 1.29 accepts `CAST(id AS TEXT) AS id` in the stream query
(the client sees `"id":"264"`). `fields` and `values` are renamed `changed_fields` and `new_values` and arrive as JSON text.

## Members

`mission_members` syncs as `synced_mission_members` (`id` cast to text, `mission_id`, `public_id`, `callsign`,
`is_owner`, `state`, `departure_reason`, `joined_at`); `user_id` is never sent. The query is
`WHERE mission_id IN mine AND (state = 'active' OR user_id = auth.user_id())`: other people's departing rows are hidden,
the user's own row arrives in either state. PowerSync 1.29 accepts `auth.user_id()` directly in a data query, so no
second `with:` parameter is needed. The `missions` rows also carry `members_can_invite` and `owner_public_id`. The
publication covers whole tables, so new columns replicate without a migration.

## Phone

The sync pass hands the app `POWERSYNC_URL` as its endpoint, which defaults to `http://localhost:8090`: fine for a
simulator, not for a phone. For a phone, start the stack with your Mac's LAN address:

```bash
POWERSYNC_URL=http://<mac-lan-ip>:8090 docker compose up --build
```
