"""Session-wide pytest fixtures, and the one session hook the test database needs.

Kept at the root of `src` so that the fixtures cover every app's `tests/` package
underneath it -- pytest discovers a conftest.py from each test's own directory upward,
not sideways, so this is the one place a fixture reaches all of them. `src` is also
named in pyproject.toml's testpaths, which is what makes pytest load this file early
enough for pytest_sessionstart below to run at all.
"""

import psycopg
import pytest
from django.conf import settings
from django.core.cache import caches
from django.db import DEFAULT_DB_ALIAS

MAINTENANCE_DATABASE = "postgres"


def pytest_sessionstart(session: pytest.Session) -> None:
    """Throw away the previous run's test database, and let Django build a new one.

    Django creates the test database at the start of a run and drops it at the end,
    and behind PgBouncer only the first half works. The drop fails with `database
    "test_shop" is being accessed by other users`: the pooler keeps its server
    connections to a database open for reuse long after the client that asked for
    them has gone, and PostgreSQL counts those as sessions. Every run after the first
    then dies on startup, trying and failing to clear the database the last one left.

    DROP DATABASE ... WITH (FORCE) terminates those sessions first, which is exactly
    what is wanted here and exactly what Django does not issue. Doing it at the start
    of the run rather than the end also means a run that crashed leaves nothing behind
    for the next one to trip over.

    --reuse-db in pyproject.toml is the other half: it stops Django attempting the
    drop it cannot do. It never actually reuses anything, because of this hook -- a
    run still gets a database built from migrations, which the suite needs. Several
    tests use transaction=True, and that truncates every table on the way out,
    including the staff roles core/migrations/0003_staff_roles.py writes; a database
    genuinely carried over from a previous run has lost them for good.
    """
    database = settings.DATABASES[DEFAULT_DB_ALIAS]
    test_database_name = database["TEST"]["NAME"] or f"test_{database['NAME']}"
    with psycopg.connect(
        dbname=MAINTENANCE_DATABASE,
        host=database["HOST"],
        port=database["PORT"],
        user=database["USER"],
        password=database["PASSWORD"],
        autocommit=True,
    ) as connection:
        connection.execute(
            psycopg.sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                psycopg.sql.Identifier(test_database_name)
            )
        )


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    """Django's cache is a process-wide store that pytest-django's transaction
    rollback never touches. Without this, a page cached by one test -- the sitemap,
    cached in config.urls since task 7.2 -- would still be the response the next
    test reads back, however different that test's own data is.
    """
    for alias in settings.CACHES:
        caches[alias].clear()
