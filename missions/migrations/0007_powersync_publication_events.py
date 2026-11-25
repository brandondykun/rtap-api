from django.db import migrations


def _in_publication(cursor):
    cursor.execute(
        "SELECT 1 FROM pg_publication_tables "
        "WHERE pubname = 'powersync' AND tablename = 'mission_events'"
    )
    return cursor.fetchone() is not None


def _publication_exists(cursor):
    cursor.execute("SELECT 1 FROM pg_publication WHERE pubname = 'powersync'")
    return cursor.fetchone() is not None


def add_events(apps, schema_editor):
    """Replicate mission events to PowerSync (Postgres only, when the publication exists)."""
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        if _publication_exists(cursor) and not _in_publication(cursor):
            cursor.execute("ALTER PUBLICATION powersync ADD TABLE mission_events")


def drop_events(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        if _publication_exists(cursor) and _in_publication(cursor):
            cursor.execute("ALTER PUBLICATION powersync DROP TABLE mission_events")


class Migration(migrations.Migration):
    dependencies = [
        ("missions", "0006_missionevent_actor_callsign"),
    ]

    operations = [
        migrations.RunPython(add_events, drop_events),
    ]
