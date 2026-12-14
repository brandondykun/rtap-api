from django.db import migrations


def _in_publication(cursor):
    cursor.execute(
        "SELECT 1 FROM pg_publication_tables "
        "WHERE pubname = 'powersync' AND tablename = 'user_inboxes'"
    )
    return cursor.fetchone() is not None


def _publication_exists(cursor):
    cursor.execute("SELECT 1 FROM pg_publication WHERE pubname = 'powersync'")
    return cursor.fetchone() is not None


def add_inboxes(apps, schema_editor):
    """Replicate the inbox stamps to PowerSync (Postgres only, when the publication exists)."""
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        if _publication_exists(cursor) and not _in_publication(cursor):
            cursor.execute("ALTER PUBLICATION powersync ADD TABLE user_inboxes")


def drop_inboxes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        if _publication_exists(cursor) and _in_publication(cursor):
            cursor.execute("ALTER PUBLICATION powersync DROP TABLE user_inboxes")


class Migration(migrations.Migration):
    dependencies = [
        ("missions", "0023_inbox"),
    ]

    operations = [
        migrations.RunPython(add_inboxes, drop_inboxes),
    ]
