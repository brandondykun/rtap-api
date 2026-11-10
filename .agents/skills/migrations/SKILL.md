---
name: migrations
description: Use whenever you change a model, create or edit a migration, or write a data migration. Covers generating, reviewing and deploying migrations safely on App Platform, where migrations run before the new code is live.
---

# Migrations

## Workflow

```bash
uv run python manage.py makemigrations <app> --name <describe_change>
uv run python manage.py sqlmigrate <app> <number>      # read the SQL before committing
uv run python manage.py makemigrations --check --dry-run   # must report no changes before done
docker compose exec web python manage.py migrate        # apply to local Postgres
```

- Always pass `--name`; never commit `000N_auto_...` names.
- Commit the migration in the same commit as the model change.
- Never edit or delete a migration that has been deployed. Fix forward with a new migration.
- Squash only by explicit decision, never as a side effect.

## Deploy safety

On App Platform the `migrate` PRE_DEPLOY job runs against the production database **while the
previous version of the code is still serving**. Every migration must therefore work with both the
old and the new code:

- **Adding** a column: make it nullable or give it a `db_default`, so old code inserting rows
  without it still works.
- **Removing** a column: first deploy code that no longer reads or writes it, then remove it in a
  later deploy.
- **Renaming** a column or table: add the new one, copy the data, switch the code, remove the old
  one, across separate deploys. Never a single `RenameField` on a live table.
- **Indexes** on large tables: use `AddIndexConcurrently` (from `django.contrib.postgres.operations`,
  with `atomic = False` on the migration).

## Data migrations

- Use `RunPython` with both a forward and a reverse function (`migrations.RunPython.noop` when
  reversing is not meaningful).
- Inside `RunPython` use `apps.get_model(...)`, never import models directly.
- Process large tables in batches.

## Postgres only

Production is Postgres; tests may run on SQLite. Postgres-specific fields or operations
(`ArrayField`, `JSONField` lookups, `django.contrib.postgres`) are fine, but test them against
Postgres (`docker compose`) before declaring done.
