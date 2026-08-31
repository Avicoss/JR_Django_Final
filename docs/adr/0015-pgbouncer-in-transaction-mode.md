# 15. PgBouncer in transaction mode, in every environment

Status: accepted (2026-08-31)

## Context

ADR 0007 left connection pooling as the last stage of the work and named PgBouncer in
transaction mode as the answer, with psycopg's own per-process pool covering the gap.
That gap has closed: the manifests exist, the web and worker Deployments have
autoscalers, and the connection budget in `deploy/base/configmap.yaml` reached 66 of the
90 connections a default PostgreSQL leaves an application -- a figure that grew with
every pod added.

A per-process pool cannot solve this. It is per process, so it multiplies with the
process count exactly as a bare connection does; put behind a real pooler it multiplies
that pooler's work instead of reducing it.

Of PgBouncer's three modes only transaction mode reduces the server-side count at all.
Session mode holds a server connection for the life of a client connection, which is the
thing being economised. Statement mode forbids multi-statement transactions outright,
and this shop's correctness is built on them (ADR 0003).

Transaction mode's cost is precise: a server connection is assigned per transaction, so
nothing a connection remembers *between* transactions survives. That is a change to what
a database connection means, not a tuning parameter, and three things in this stack
assumed the old meaning.

## Decision

PgBouncer runs in transaction mode in front of PostgreSQL, and every process reaches the
database through it. `DATABASE_URL` names the pooler and never the instance.

It runs in Docker Compose and in CI as well as in Kubernetes, from the same
`docker/pgbouncer/pgbouncer.ini`. A pooler only in production would mean the suite
tested a set of guarantees the shop does not have.

The settings the mode requires live in `src/config/settings/base.py`, not in
`production.py`, for the same reason:

- `prepare_threshold` is `None`, so psycopg never names a prepared statement on a server
  connection it will not get back. Django's psycopg 3 backend already defaults to this;
  it is pinned here so the value is stated where `OPTIONS` is edited.
- `DISABLE_SERVER_SIDE_CURSORS` is on. A cursor declared in one transaction is not there
  when the next statement lands somewhere else.

`max_prepared_statements` is 0 in PgBouncer's configuration. Since 1.24 it defaults to
200, and PgBouncer would then track prepared statements itself and replay them onto
whichever server connection a transaction lands on -- which would hide the problem
rather than settle it, and would move the guarantee into the pooler. An older PgBouncer,
or a managed pooler with no equivalent, would then break the shop quietly and under
load.

The psycopg pool in `production.py` is removed, and `DJANGO_DB_POOL_MIN` /
`DJANGO_DB_POOL_MAX` with it. `CONN_MAX_AGE` returns to being read from the environment:
what a process now holds open between requests is a client connection to the pooler,
which costs PostgreSQL nothing.

## Consequences

The connection budget splits in two. Connections into PgBouncer grow with the pod count
and are cheap; connections PgBouncer opens to PostgreSQL are capped by pool size times
replica count and are the only ones `max_connections` sees. The web and worker
autoscalers can be raised threefold without PostgreSQL hearing about it. The arithmetic
is written out in `deploy/base/configmap.yaml`.

What is given up is session-level state: `SET` outside a transaction, `LISTEN`,
`WITH HOLD` cursors, advisory locks held across transactions, and server-side prepared
statements. None of these are used, and this record is what stands between the shop and
the first one that is.

Row locking is unaffected, and this is the part worth being explicit about because it is
the first thing a reader worries about. PgBouncer assigns a server connection for the
whole of a transaction and takes it back only at COMMIT or ROLLBACK. Every
`select_for_update()` in this project is inside `transaction.atomic()`, so the lock, the
read and the write that follows are all on one connection and one PostgreSQL session.
`SELECT ... FOR UPDATE` outside a transaction would be the unsafe case -- it releases
its lock immediately and is already meaningless without one.

Two costs are real and new. A burst of concurrent transactions wider than the pool waits
at the pooler instead of being refused by PostgreSQL; waiting is the better failure, but
`SHOW POOLS`' `maxwait` column is now something worth watching. And the pooler is on the
path of every query, so its own availability is the shop's -- hence two replicas and a
PodDisruptionBudget.

The test suite pays a smaller one. `DROP DATABASE` needs every other session on that
database gone, and the pooler keeps server connections to it open long after the client
that asked for them has left, so Django's teardown drop fails and every subsequent run
dies trying to clear what the last one left. `src/conftest.py` drops the test database at
the start of a run instead, with `FORCE`, and `--reuse-db` stops Django attempting the drop
it cannot do. Nothing is carried between runs.
