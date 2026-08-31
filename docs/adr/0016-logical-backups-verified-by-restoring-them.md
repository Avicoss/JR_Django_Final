# 16. Logical backups, verified by restoring them

Status: accepted (2026-08-31)

## Context

PostgreSQL is a managed service (ADR 0007, and `deploy/base/kustomization.yaml` deploys
nothing for it), so it takes block-level snapshots of its own. That is a reason to think
about what a second kind of backup adds, not a reason to stop there.

A snapshot restores an instance. It comes back on that provider, in that region, at that
major version, reachable through that provider's console; its retention is that
provider's policy; and it shares its blast radius with the instance, because they are the
same object in the same account. An account closed, a project deleted or a credential
compromised takes both. Recovering one table somebody truncated by hand means standing up
a whole second instance to read it out of.

There is a second question underneath, and it is the one that actually decides this. A
dump of *this* database is not a file of rows. The guarantees this project is built on
are in the schema, not in the application: the append-only trigger on the stock ledger
(ADR 0003), the trigger that caps a refund at its payment, the check constraints that
make overselling impossible, the functional unique index on `lower(email)` (ADR 0008),
the `unaccent` and `pg_trgm` extensions, `immutable_unaccent`, and three generated
full-text columns that the database computes rather than stores in any dump. A backup
that brings the rows back without those brings back a shop with no rules, and it would
look like it had worked.

`manage.py dumpdata` is the tool that fails exactly that way. It serialises model
instances and carries no trigger, no constraint, no index, no extension, no generated
column and no sequence position. It is not a backup of this database and never was.

## Decision

A `CronJob` takes a nightly `pg_dump --format=custom --create` and writes it to object
storage. `deploy/base/backup-cronjob.yaml` is the manifest and carries the reasoning for
each part of it.

Three things about it are decisions rather than detail.

It connects straight to PostgreSQL and not through PgBouncer. `pg_dump` sets session
state and then reads the whole database under one snapshot, and a transaction pooler
promises nothing about a connection between transactions (ADR 0015). It works against a
single client, which is the failure mode rather than the reassurance. `DATABASE_URL_DIRECT`
in `deploy/base/secret.yaml` is the connection, shared with the migration Job, which
bypasses the pooler for a related reason.

It writes to its own bucket with its own credential, and not to the media bucket. The
media bucket is read by browsers with no signature at all (`base.py`'s `STORAGES` sets
`querystring_auth` to `False`), so a dump placed there would publish the shop's customers
and orders to anyone who guessed a filename. Separate credentials also mean that reaching
a web pod does not reach the backups.

Retention is an object lifecycle rule on that bucket, not a delete loop in the Job. A Job
that deletes old dumps needs a credential that can delete dumps, which is the single power
an attacker who reached this pod would most want.

The period is **thirty days**, set by the owner. A nightly dump makes that thirty points to
return to, which is what corruption noticed late actually needs -- the case that ends shops
is not a database that fell over but a mistake found a fortnight after it was made. Thirty
days is also short: a dump carries addresses, telephone numbers and everything anybody has
ever bought, so every further month it is kept is another month it can be lost. The bound
is as useful from above as from below.

One thing this does not yet settle: whether the bucket refuses deletion. Without an object
lock, whoever reaches the storage removes the dumps along with everything else, and thirty
days becomes none at the moment they matter most. The Job is already denied the power to
delete, for that reason; a lock on the bucket finishes the same argument and belongs with
whoever creates it.

And the part that makes any of it real: the restore is rehearsed rather than assumed.
`scripts/restore-drill.sh` dumps a database with the same flags the CronJob uses, restores
it into a scratch database, and proves the two are the same database -- the schema
compared byte for byte, row counts per table, the generated search vectors compared by
checksum, and the application itself answering over HTTP against the restored copy. It
runs against the Compose stack, so it needs no cluster and can be run any day.

## Consequences

The restore has been performed, not described. Against the development database the
schema comes back identical across 2688 lines of DDL, all 41 tables match row for row,
and the storefront and search both answer from the restored copy. Both triggers, the
check constraints and the case-insensitive email index refuse the writes they are there
to refuse, in the restored database, on data that arrived through `pg_restore`.

Two properties of this schema turned out to matter more than expected, and both are
reasons the drill checks what it checks.

The full-text vectors are not in the dump at all. `pg_dump` omits generated columns and
PostgreSQL recomputes them as the rows load, which needs the `unaccent` extension, its
rules file, and `immutable_unaccent` all present and identical on the target. A restore
onto a host whose `unaccent.rules` differ produces a database that passes every other
check and quietly returns different search results. The rules file ships with the
PostgreSQL installation and is not in any dump, so "the same PostgreSQL 17" means the same
build, not merely the same version. The drill compares the vectors by checksum for this
reason.

Nothing fires during the restore that could refuse a row. `pg_dump` writes triggers,
indexes and constraints after the data, so the ledger guard is created once the ledger is
already loaded. This is what makes it possible to hold to the rule that a backup may never
be made easier by loosening a guarantee: `pg_restore --disable-triggers` is not needed
here, and must not be used, because a drill that switches off the thing it is checking has
proved nothing.

Three things are outside this file and are recovered separately. Product photographs live
in object storage and the rows carry only their keys. Redis holds sessions, and an
anonymous cart is reached through a token kept in one (ADR 0002), so a database restored
beside a lost Redis has carts nobody can find. And PostgreSQL roles are cluster-level:
`pg_dump` of one database does not contain them, so a restore onto a fresh instance
creates the application role first or every `ALTER ... OWNER` in the archive fails. A
recovery that forgets any of the three looks successful and is not. The README's "Backups
and restoring" section is the procedure that covers all of them.

The cost is a nightly job holding one snapshot open for the length of a dump, which holds
back vacuum for that long, and a scratch volume on a node large enough for the dump. Both
are irrelevant at this shop's size and both stop being irrelevant at some size. The point
at which a logical dump is the wrong tool is the point at which physical backups with WAL
archiving become the right one, and that is a decision for its own record.
