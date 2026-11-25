# PowerSync in production

What the production PowerSync service needs from the managed Postgres. Local setup: `powersync/README.md`.

- **wal_level:** already `logical` on the DigitalOcean managed database (see `2026-11-17-postgres-wal-level.md`).
- **Publication:** comes from migration `missions/0005_powersync_publication` (named `powersync`, tables `missions`,
  `mission_members`, `map_items`, `overlays`, `map_item_overlays`). It runs with the normal pre-deploy migrations;
  nothing to create by hand. Adding a synced table later means `ALTER PUBLICATION powersync ADD TABLE ...` in a
  migration.
- **Replication role:** a dedicated user for PowerSync's `replication.connections` URI, not the app user:

  ```sql
  CREATE ROLE powersync_role WITH LOGIN PASSWORD '...' REPLICATION BYPASSRLS;
  GRANT SELECT ON missions, mission_members, map_items, overlays, map_item_overlays TO powersync_role;
  ```

  On DigitalOcean, `REPLICATION` may need the `doadmin` user or the control panel; check before the deploy.
- **Storage:** a separate database (e.g. `powersync_storage`) and user that owns it (PowerSync creates its own schema
  there, so it needs `CREATE`). Postgres 14+ allows it on the same server as the source.
- **TLS:** production URIs use `sslmode: verify-full` (the local config uses `disable`).
- **Auth:** `client_auth.jwks_uri` is the public `https://<api-host>/api/v1/auth/jwks.json`, and `audience` is only
  `rtap-sync`, never `rtap`, so an access token can't open sync.
- **API:** set `POWERSYNC_URL` in `.do/app.yaml` to the public service URL; empty means the sync pass answers 503
  `sync_unavailable`.
