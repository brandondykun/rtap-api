import pytest
from django.db import connection

pytestmark = pytest.mark.django_db

postgres_only = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="the publication exists on Postgres only"
)


@postgres_only
def test_publication_includes_mission_events():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename FROM pg_publication_tables "
            "WHERE pubname = 'powersync' AND tablename = 'mission_events'"
        )
        assert cursor.fetchone() is not None


@postgres_only
def test_publication_includes_user_inboxes():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename FROM pg_publication_tables "
            "WHERE pubname = 'powersync' AND tablename = 'user_inboxes'"
        )
        assert cursor.fetchone() is not None
