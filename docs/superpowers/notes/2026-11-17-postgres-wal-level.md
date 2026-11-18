# Postgres wal_level check (PowerSync)

**What to run:** on the DigitalOcean managed Postgres database, run `SHOW wal_level;`.

**Why:** PowerSync reads changes through logical replication, which needs `wal_level = logical`. The shared
mission tables (`missions`, `map_items`, `overlays`, `map_item_overlays`) are meant to be replicated, so the managed
database must allow it before the sync project starts.

**Result:** `logical` (checked 2026-11-17 on the DigitalOcean managed database, `defaultdb`). Logical replication is available; no change needed before the sync project.
