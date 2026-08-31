"""What PgBouncer's transaction mode costs, pinned down.

The pooler hands the next transaction whichever server connection happens to be free,
so anything a connection remembers between transactions is remembered by the wrong
one. Server-side prepared statements are the sharpest case: psycopg names a statement
on one server connection, the next transaction lands on another, and the query fails
with `prepared statement "_pg3_0" does not exist` -- intermittently, under load, and
only once a code path is hot enough to have been prepared at all.

Two of the tests below run the identical scenario and differ in one setting. The one
that turns the hazard on has to fail, or the one that leaves it off proves nothing.
"""

import copy
import threading

import psycopg
import pytest
from django.conf import settings
from django.db import DEFAULT_DB_ALIAS, ProgrammingError, connections, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.utils import ConnectionHandler

# A query is prepared once psycopg has seen its text prepare_threshold times, so this
# only has to sit comfortably above the threshold the hazardous connection sets.
EXECUTIONS_BEFORE_PREPARING = 10

# How many server connections the pooler may hand out before the search for one
# particular backend is given up on. Well under docker/pgbouncer/pgbouncer.ini's
# default_pool_size, and only reached when there is no pooler in front at all -- which
# is what the skip reports.
MAX_PINNED_BACKENDS = 16

THREAD_TIMEOUT_SECONDS = 30.0

BACKEND_PID = "SELECT pg_backend_pid()"

# Identical text on every execution, which is what psycopg keys a prepared statement
# on. The cast makes it a parameterised query: Django's default client-side binding
# never reaches psycopg's prepared-statement path at all, and the hazardous connection
# below turns server-side binding on precisely so that it does.
REPEATED_QUERY = "SELECT %s::int + 1"

# A prepared statement outlives the client that made it: PgBouncer keeps its server
# connections long after a client has gone and nothing deallocates on the way out. So
# the pool has to be swept before the test provokes anything, or a leftover _pg3_0 from
# an earlier run decides the outcome -- as a duplicate-name error if the text has since
# changed, or, worse, as a silent success on a statement nobody meant to run.
DEALLOCATE_ALL = "DEALLOCATE ALL"


class PinnedBackends:
    """Threads that each hold a transaction open, pinning one server connection apiece.

    A pooled server connection goes back to PgBouncer when its transaction ends, so
    holding a transaction open is the only way a client can say "not this one" about a
    particular PostgreSQL backend.
    """

    def __init__(self) -> None:
        self._release = threading.Event()
        self._threads: list[threading.Thread] = []

    def pin_one_more(self) -> int | None:
        """Take one further server connection out of the pool; its backend pid, or None."""
        pinned = threading.Event()
        backend_pid: list[int] = []

        def hold() -> None:
            try:
                with transaction.atomic():
                    with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
                        cursor.execute(DEALLOCATE_ALL)
                        cursor.execute(BACKEND_PID)
                        row = cursor.fetchone()
                    if row is not None:
                        backend_pid.append(int(row[0]))
                    pinned.set()
                    self._release.wait(THREAD_TIMEOUT_SECONDS)
            finally:
                pinned.set()
                connections[DEFAULT_DB_ALIAS].close()

        thread = threading.Thread(target=hold)
        thread.start()
        self._threads.append(thread)
        pinned.wait(THREAD_TIMEOUT_SECONDS)
        return backend_pid[0] if backend_pid else None

    def release(self) -> None:
        self._release.set()
        for thread in self._threads:
            thread.join(THREAD_TIMEOUT_SECONDS)


def sweep_the_pool_clean() -> None:
    """Deallocate every prepared statement on every server connection the pooler holds.

    All of them are held at once rather than one after another, because releasing one
    only hands the same connection back for the next sweep to find again. PgBouncer
    gives out the connections it already has before opening new ones, so holding
    MAX_PINNED_BACKENDS of them reaches everything that was in the pool beforehand.
    """
    sweep = PinnedBackends()
    try:
        for _ in range(MAX_PINNED_BACKENDS):
            sweep.pin_one_more()
    finally:
        sweep.release()


def connection_with(options: dict[str, object]) -> BaseDatabaseWrapper:
    """A second connection to the test database, differing only in OPTIONS.

    It gets a ConnectionHandler of its own so that pytest-django's connection keeps the
    configuration the rest of the suite runs on.
    """
    databases = copy.deepcopy(settings.DATABASES)
    databases[DEFAULT_DB_ALIAS]["OPTIONS"] = {
        **databases[DEFAULT_DB_ALIAS].get("OPTIONS", {}),
        **options,
    }
    return ConnectionHandler(databases)[DEFAULT_DB_ALIAS]


def prepare_then_move_to_another_backend(
    connection: BaseDatabaseWrapper, pinned: PinnedBackends
) -> None:
    """Get a query prepared, then guarantee the next one runs somewhere else.

    The preparation runs inside one transaction so that it cannot be split across two
    server connections: the pooler holds one for the length of a transaction, which is
    the guarantee the rest of this project's row locking rests on. Whichever backend
    that turns out to be is then pinned by a thread of its own, so the execution after
    it cannot land back on the statement it prepared.

    Skips when that backend can never be taken by another connection, which is what
    running against PostgreSQL directly looks like: every connection has a backend to
    itself, nothing rotates, and there is nothing here to test.
    """
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        cursor.execute(BACKEND_PID)
        row = cursor.fetchone()
        assert row is not None
        prepared_on = int(row[0])
        for value in range(EXECUTIONS_BEFORE_PREPARING):
            cursor.execute(REPEATED_QUERY, (value,))
            cursor.fetchone()

    for _ in range(MAX_PINNED_BACKENDS):
        if pinned.pin_one_more() == prepared_on:
            return
    pytest.skip(
        "the connection under test was never handed a backend another connection could "
        "take, so there is no transaction pooler in front of PostgreSQL here"
    )


@pytest.mark.django_db(transaction=True)
def test_a_prepared_statement_does_not_survive_the_pooler_moving_the_connection() -> None:
    """The failure this whole task exists to prevent, provoked on purpose.

    Server-side binding is what puts psycopg on the prepared-statement path at all,
    and prepare_threshold is what makes it take that path. Django steers away from
    both by default and src/config/settings/base.py pins one of them; a change to
    OPTIONS that turned them on is a change this raises on.

    It also fails if PgBouncer's max_prepared_statements is ever turned back on, which
    would mean the shop had quietly started depending on a pooler feature for
    correctness instead of on its own configuration.
    """
    sweep_the_pool_clean()
    connection = connection_with({"server_side_binding": True, "prepare_threshold": 5})
    pinned = PinnedBackends()
    try:
        prepare_then_move_to_another_backend(connection, pinned)
        with pytest.raises(ProgrammingError) as refusal, connection.cursor() as cursor:
            cursor.execute(REPEATED_QUERY, (EXECUTIONS_BEFORE_PREPARING,))
        # The driver's own error class and not just Django's wrapper, which every
        # database error arrives in: a typo in the query above would otherwise read as
        # this test passing.
        assert isinstance(refusal.value.__cause__, psycopg.errors.InvalidSqlStatementName)
        assert 'prepared statement "_pg3_0" does not exist' in str(refusal.value)
    finally:
        pinned.release()
        connection.close()


@pytest.mark.django_db(transaction=True)
def test_a_repeated_query_survives_the_pooler_moving_the_connection() -> None:
    """The same scenario, on the settings the application actually runs."""
    connection = connection_with({})
    pinned = PinnedBackends()
    try:
        prepare_then_move_to_another_backend(connection, pinned)
        with connection.cursor() as cursor:
            cursor.execute(REPEATED_QUERY, (EXECUTIONS_BEFORE_PREPARING,))
            assert cursor.fetchone() == (EXECUTIONS_BEFORE_PREPARING + 1,)
    finally:
        pinned.release()
        connection.close()


def test_the_database_is_configured_for_a_transaction_pooler() -> None:
    """Both settings a transaction pooler needs, read as psycopg will receive them.

    Asserted through get_connection_params rather than off DATABASES, because what
    matters is the value that reaches the driver: Django defaults prepare_threshold to
    None for psycopg 3 for this exact reason, and the point here is that nothing in
    OPTIONS has overridden it back.
    """
    connection = connections[DEFAULT_DB_ALIAS]
    assert connection.get_connection_params()["prepare_threshold"] is None
    assert settings.DATABASES[DEFAULT_DB_ALIAS]["DISABLE_SERVER_SIDE_CURSORS"] is True
