# 17. Expand and contract, because a rollout serves two releases at once

Status: accepted (2026-08-31)

## Context

`deploy/base/web-deployment.yaml` rolls out with `maxUnavailable: 0` and `maxSurge: 1`,
and the migration Job runs to completion before any new pod starts
(`deploy/base/migrate-job.yaml`, and the sequence in the README). Both of those are
right on their own. Together they mean something nothing in this repository stated: for
the length of every deploy, the old code and the new code are both serving customers, and
they are serving them against one schema, the new one.

So a migration that drops a column, renames one, or requires a column the old code has
never heard of does not break the next release. It breaks the release that is running, in
production, during the rollout, for real customers -- and it breaks the pods that were
working a second earlier, which is the hardest kind of failure to attribute.

This is not hypothetical here. Four migrations already in the repository would have done
it. `orders/0005` added `shipping_method_name` and `orders/0006` added `language`, both
`NOT NULL` on `orders_order`, which every checkout writes. Reproduced against the
development database, an insert shaped like the code from before those migrations fails
with `null value in column "shipping_method_name" ... violates not-null constraint`: a
customer reaching the end of a checkout that had already reserved their stock, and a
server error. `catalog/0006` and `catalog/0007` are the same shape on the catalogue
tables. Three of the four carry a `default=`, which is what makes the mistake ordinary --
Django uses a Python default to backfill the existing rows and then drops it from the
column, so it protects nothing once the migration has finished. `db_default=` is the one
that stays.

None of them ever ran against a cluster, because the manifests have never been applied.
They cost nothing. They were found by writing the check described below, not in review of
any of the four.

A second question sits next to this one. A migration takes `ACCESS EXCLUSIVE` locks, and a
lock request that waits is also a lock request that blocks everything behind it: one
`ALTER TABLE` queued behind one long-running `SELECT` stops every write to that table for
as long as the `SELECT` runs, and the shop stops taking orders without anything having
failed.

## Decision

Every schema change is split in two, and the halves ship in different releases.

The expand half adds and never removes: a new column is nullable or carries a `db_default`,
a rename is a new name added beside the old one, and the new code writes both. It is safe
for the old code to be running against it, because nothing the old code names has moved.

The contract half removes what is no longer read -- the old column, the old name, the
looser constraint -- and ships only once nothing that remembers the old shape is still
running. That is a release later, not a step later in the same one.

`tests/test_migration_safety.py` refuses the part of this a machine can decide:
`RemoveField`, `RenameField`, `DeleteModel`, `RenameModel`, `AlterModelTable`, and an
`AddField` that leaves a `NOT NULL` column with no `db_default` on a table that already
existed. Those break the old code whatever the data looks like. A migration that is
genuinely the contract half goes on the list in that file, with its reason, which makes
the list the record of every deliberate break rather than a way around the check.

`AddConstraint` and `AlterField` are deliberately outside it, and they are the reviewer's
job instead. Whether a new constraint breaks the old code depends on what data that code
can produce -- `orders/0003` adds a unique constraint on `idempotency_key` and is safe
only because the old code writes `NULL` there and PostgreSQL lets `NULL`s repeat. Whether
an `AlterField` is dangerous depends on the field: `orders/0004` alters `Order.status` and
emits no DDL at all. Flagging either class would flag nearly every migration in the
project, and a check that fires on everything is a check people learn to wave through.

For the lock: the migration Job connects with `PGOPTIONS=-c lock_timeout=5s`. A migration
that cannot take its lock within five seconds gives up, and the Job fails visibly instead
of the shop stopping quietly. This is also why that Job is the one workload that does not
go through PgBouncer -- transaction mode does not carry session state (ADR 0015), and
PgBouncer refuses `PGOPTIONS` at connection time outright, so through the pooler the
setting would either prevent the connection or, if waved through by
`ignore_startup_parameters`, be silently absent.

`statement_timeout` is deliberately not set with it. A migration's own work is
legitimately slow -- a GIN index over the catalogue -- so a statement timeout short enough
to be useful would fail correct migrations and one long enough to be safe would never
fire.

**The rule covers a URL that an already-loaded page will call, not only the schema.** The
reasoning is the one above with the word "column" replaced: a rollout serves two releases
at once, and a page rendered by the old one keeps running in somebody's browser long
after the pod that sent it is gone. Every address that page will still request has to
answer. Task 9.2 renamed `checkout/shipping-cost/` to `checkout/totals/`, correctly --
the endpoint returns a discount and a total now, not a shipping cost -- and a checkout
open across that deploy would have posted to the old path, got a 404, and had its summary
stop updating while the page still looked right, with the customer finding out at the
total. So the old path stays, aliased to the same view, and deleting it is the contract
half: a later release, once no page that names it is still open, and not a tidy-up in the
same commit. The same applies to a form field a live page will submit and to the shape of
a response a live page will parse. `tests/test_migration_safety.py` cannot check any of
this -- there is no equivalent of an `AddField` to look at -- so it is a review question,
which is what this paragraph is for.

## Consequences

Two releases are needed where one would have done, and there is a period between them in
which the schema carries something nobody reads. That is the cost, it is paid every time,
and it is smaller than a checkout that returns a server error to customers who are
mid-purchase.

`lock_timeout` bounds waiting for a lock and not holding one, and the difference is worth
being exact about, because the name suggests otherwise. A migration whose own statement
takes ten minutes holds `ACCESS EXCLUSIVE` for ten minutes and this setting does nothing
about it. That half is a rule about how migrations are written: an index on a live table
is built with `AddIndexConcurrently`, and an operation that rewrites a table is split or
done in the background rather than in a migration. No migration in this project needs
either yet -- every index here was added with its table or on a table small enough not to
matter -- and this is the record that says what to do at the first one that does.

A migration that fails leaves a knowable state, which is what makes `backoffLimit: 0`
safe. Django wraps each migration in a transaction on PostgreSQL, and no migration in this
repository sets `atomic = False`, so the one that failed rolled back whole and every
migration before it in the run is committed. No new code has started, because the rollout
applies the Job first and waits for it. So the shop is left running the previous release
against a schema part-way to the new one -- which it can survive, precisely because
everything applied so far was an expand step. The README's "When a migration fails"
section is the procedure.

The check in `tests/test_migration_safety.py` cannot see a `RunSQL` or a `RunPython` that
does the same damage, and no static check could. What it does is stop the accidental
version -- the `RemoveField` that `makemigrations` wrote because a field was deleted from
a model -- which is the version that actually happens.
