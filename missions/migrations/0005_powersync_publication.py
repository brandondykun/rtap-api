from django.db import migrations

TABLES = "missions, mission_members, map_items, overlays, map_item_overlays"


def create_publication(apps, schema_editor):
    """PowerSync replicates through a publication named `powersync` (Postgres only)."""
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_publication WHERE pubname = 'powersync'")
        if cursor.fetchone() is None:
            cursor.execute(f"CREATE PUBLICATION powersync FOR TABLE {TABLES}")


def drop_publication(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("DROP PUBLICATION IF EXISTS powersync")


class Migration(migrations.Migration):
    dependencies = [
        ("missions", "0004_deleted_rows"),
    ]

    operations = [
        migrations.RunPython(create_publication, drop_publication),
    ]
