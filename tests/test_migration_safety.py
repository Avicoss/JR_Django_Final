"""A migration the pods that are still running cannot survive, refused before it ships.

deploy/base/web-deployment.yaml rolls out with maxUnavailable 0 and maxSurge 1, and the
migration Job has already finished by the time the first new pod starts. So for the
length of every deploy the old code and the new code serve customers against one schema,
and it is the new one. A migration that removes a column, renames one, or requires a
column the old code has never heard of does not break the next release -- it breaks the
release that is running, in production, while customers are on the site.

ADR 0017 is the rule that avoids it: every schema change is split into an expand step
the old code survives and a contract step in a later release, once nothing is left
running that remembers the old shape. This is the part of that rule a machine can check.

It checks less than the rule states, and the gap is deliberate rather than an oversight.
Two kinds of change break old code only depending on what data that code can produce:

  - AddConstraint and AlterUniqueTogether. orders/migrations/0003 adds a unique
    constraint on idempotency_key, and old code is safe from it only because the column
    it writes there is NULL and PostgreSQL lets NULLs repeat. Deciding that needs
    someone to read what the old code writes.
  - AlterField. orders/migrations/0004 alters Order.status and emits no DDL at all -- it
    changes the choices a Python field validates against. The same operation class can
    also narrow a column to NOT NULL and break every insert. Which one it is depends on
    the field, and there is no honest way to answer it from the operation alone.

Flagging those would mean flagging almost every migration in the project, and a check
that fires on everything is a check people learn to wave through. They stay a review
question, named in ADR 0017 so that the reviewer has something to read.

RunSQL and RunPython are outside this too, for the plainer reason that no static check
reads intent out of a SQL string.
"""

from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.db import models
from django.db.migrations import operations
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.migration import Migration
from django.db.models.fields import NOT_PROVIDED

# Operations that break code running against the old schema whatever the data looks
# like: the old code names a column or a table that is no longer there under that name.
RENAMES_OR_REMOVALS = (
    operations.DeleteModel,
    operations.RemoveField,
    operations.RenameField,
    operations.RenameModel,
    operations.AlterModelTable,
)

# Migrations this check refuses that are in the repository anyway. There are exactly two
# reasons an entry belongs here, and both have to be written next to it:
#
#   - it is the contract half of an expand-and-contract pair, shipping in a release of
#     its own after the expand half has been running long enough that nothing remembering
#     the old shape is left; or
#   - it predates this check, is already applied everywhere, and cannot be rewritten.
#
# Every entry today is the second kind. All four were found by this test rather than in
# review, and none of them was ever rolled out -- the manifests have not been applied to
# a cluster -- so what they cost was nothing. What they show is how ordinary the mistake
# is: not one of them looks dangerous, and three of them carry a `default=` that reads
# like the answer. Django applies a Python default to backfill the existing rows and then
# drops it from the column, so a `default=` protects nothing after the migration ends.
# `db_default=` is the one that stays, and is what a new field of this shape should use.
REFUSED_BUT_PRESENT: dict[tuple[str, str], str] = {
    ("catalog", "0006_productvariant_position"): (
        "position, PositiveSmallIntegerField(default=0), NOT NULL with no db_default"
    ),
    ("catalog", "0007_variant_and_image_timestamps"): (
        "updated_at, auto_now, which has no default the database keeps at all"
    ),
    # The two that would actually have been noticed. orders_order is written by every
    # checkout, so an old web pod placing an order between this migration finishing and
    # that pod being replaced fails with `null value in column "shipping_method_name"
    # ... violates not-null constraint`, and the customer sees a server error at the end
    # of a checkout that had already reserved their stock.
    ("orders", "0005_order_shipping_method_name"): (
        "shipping_method_name, CharField(default=''), NOT NULL with no db_default"
    ),
    ("orders", "0006_order_admin_notification_sent_at_and_more"): (
        "language, CharField(default='uk'), NOT NULL with no db_default"
    ),
}


def _project_app_labels() -> frozenset[str]:
    """The apps whose migrations this project writes, as opposed to its dependencies."""
    source_root = Path(settings.BASE_DIR) / "src"
    return frozenset(
        config.label
        for config in apps.get_app_configs()
        if Path(config.path).is_relative_to(source_root)
    )


def _adds_a_column_the_old_code_cannot_omit(
    operation: operations.base.Operation, created_by_this_migration: frozenset[str]
) -> bool:
    """Whether an AddField leaves a NOT NULL column with no default the database applies.

    Django never turns a Python `default` into a database default: it backfills with the
    value and then drops it again. Only `db_default` survives the migration, so only
    `db_default` keeps an insert from code that does not know the column working.
    """
    if not isinstance(operation, operations.AddField):
        return False
    if operation.model_name_lower in created_by_this_migration:
        # The table did not exist a moment ago, so there is no old code writing to it.
        return False
    field = operation.field
    if isinstance(field, models.GeneratedField):
        # The database computes it. No insert names it, and none can.
        return False
    if field.null or field.many_to_many:
        return False
    return field.db_default is NOT_PROVIDED


def _incompatible_operations(migration: Migration) -> list[str]:
    created_by_this_migration = frozenset(
        operation.name_lower
        for operation in migration.operations
        if isinstance(operation, operations.CreateModel)
    )
    found = []
    for operation in migration.operations:
        if isinstance(operation, RENAMES_OR_REMOVALS):
            found.append(f"{type(operation).__name__}: {operation.describe()}")
        elif _adds_a_column_the_old_code_cannot_omit(operation, created_by_this_migration):
            found.append(f"AddField without a database default: {operation.describe()}")
    return found


def test_no_migration_breaks_the_release_that_is_still_serving() -> None:
    loader = MigrationLoader(connection=None, ignore_no_migrations=True)
    project_apps = _project_app_labels()

    refused = {
        key: reasons
        for key, migration in sorted(loader.disk_migrations.items())
        if key[0] in project_apps and key not in REFUSED_BUT_PRESENT
        for reasons in [_incompatible_operations(migration)]
        if reasons
    }

    assert not refused, (
        "These migrations would break the pods still running the previous release "
        "during the rollout that applies them:\n\n"
        + "\n".join(
            f"  {app}/{name}\n" + "\n".join(f"      {reason}" for reason in reasons)
            for (app, name), reasons in refused.items()
        )
        + "\n\nSplit the change in two (ADR 0017): ship the expand half now -- the new "
        "column nullable or with a db_default, the new name alongside the old one, both "
        "written by the new code -- and the contract half in a later release, once "
        "nothing that remembers the old shape is still running. When this migration is "
        "that later release, add it to REFUSED_BUT_PRESENT with the reason."
    )


def test_every_refused_migration_on_the_list_still_exists_and_still_offends() -> None:
    """A stale entry turns the list above into a blanket nobody reads."""
    loader = MigrationLoader(connection=None, ignore_no_migrations=True)

    for key, reason in REFUSED_BUT_PRESENT.items():
        migration = loader.disk_migrations.get(key)
        assert migration is not None, f"{key} is listed but no such migration exists"
        assert _incompatible_operations(migration), (
            f"{key} is listed as {reason!r} but no longer contains anything the check "
            "would refuse; remove it from REFUSED_BUT_PRESENT"
        )
