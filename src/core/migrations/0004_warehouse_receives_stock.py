"""The three roles again, with the Warehouse now able to put goods on the shelf.

A new copy of the whole table rather than an edit of 0003_staff_roles or a pair of add
calls against it, which is what that migration's own docstring asks for: a data migration
is a statement about one point in history, and what a role is at this point has to be
readable off one dict in one file. The two files are meant to be compared side by side --
the only difference is the two rights added to WAREHOUSE below.

Everything 0003 explains about the traps here still applies and is not repeated: the
post_migrate signal has not run yet on a fresh database, so the permission rows are
created up front by _create_missing_permissions; the lookups use get() so that a missing
row stops the deployment rather than thinning a role; and a codename is unique per
content type, so every lookup is keyed on the pair.
"""

from django.apps import apps as global_apps
from django.contrib.auth.management import create_permissions
from django.db import migrations

FULL = ("add", "change", "delete", "view")
VIEW = ("view",)

CATALOGUE = "Catalogue"
WAREHOUSE = "Warehouse"
SUPPORT = "Support"

# (app_label, model) -> the actions granted on it. A codename is action_model, which the
# custom order and stock rights follow as well, so the table reads the same way throughout.
ROLES: dict[str, dict[tuple[str, str], tuple[str, ...]]] = {
    # The people who put products on the shop. Nothing here reaches an order, a
    # customer, the stock ledger or money.
    CATALOGUE: {
        ("catalog", "brand"): FULL,
        ("catalog", "category"): FULL,
        ("catalog", "product"): FULL,
        ("catalog", "productimage"): FULL,
        ("catalog", "productvariant"): FULL,
    },
    # The people who pick and pack. They look a SKU up in the catalogue and never edit
    # it, they read the ledger (which is read-only for everyone, ADR 0003), and the only
    # thing they change is how far along an order is.
    #
    # And, from this migration, what is on the shelf. receive and stocktake are the two
    # stock actions on the variant change list; both write through record_movement, so
    # neither is a grant on the ledger itself, which stays read-only for everybody. They
    # are two rights rather than one because they are two jobs: booking in a delivery is
    # ordinary daily work, while writing a shortage off is how stock leaves the books
    # without a sale, and a shop can reasonably want the second in fewer hands.
    WAREHOUSE: {
        ("catalog", "product"): VIEW,
        ("catalog", "productvariant"): VIEW,
        ("inventory", "stockitem"): ("view", "receive", "stocktake"),
        ("inventory", "stockmovement"): VIEW,
        ("orders", "order"): ("view", "fulfil"),
        ("orders", "orderitem"): VIEW,
    },
    # The people who answer the customer. They look at an account, they read what was
    # paid and what was sent back, they moderate reviews, and the one thing they change
    # about an order is that it stops. Refunding is not on this list on purpose: nobody
    # issues one from a list page, it happens on the cancellation path (ADR 0012).
    SUPPORT: {
        ("cart", "cart"): VIEW,
        ("cart", "cartitem"): VIEW,
        ("orders", "order"): ("view", "cancel"),
        ("orders", "orderitem"): VIEW,
        ("payments", "payment"): VIEW,
        ("payments", "refund"): VIEW,
        # change, not a custom codename: every field of a review is read-only in the
        # admin, so the only thing left to change about one is whether it is published,
        # which is what the two moderation actions do.
        ("reviews", "review"): ("view", "change"),
        ("users", "address"): VIEW,
        ("users", "user"): VIEW,
    },
}


def _create_missing_permissions(using):
    """Do the post_migrate signal's work early, for the apps the table above names."""
    app_labels = {app_label for role in ROLES.values() for app_label, _model in role}
    for app_label in sorted(app_labels):
        create_permissions(
            global_apps.get_app_config(app_label),
            verbosity=0,
            interactive=False,
            using=using,
        )


def create_roles(apps, schema_editor):
    using = schema_editor.connection.alias
    _create_missing_permissions(using)
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    ContentType = apps.get_model("contenttypes", "ContentType")

    for group_name, declared in ROLES.items():
        granted = []
        for (app_label, model), actions in declared.items():
            content_type = ContentType.objects.using(using).get(app_label=app_label, model=model)
            granted += [
                Permission.objects.using(using).get(
                    content_type=content_type, codename=f"{action}_{model}"
                )
                for action in actions
            ]
        group, _created = Group.objects.using(using).get_or_create(name=group_name)
        # set(), not add(), for the reason 0003 gives: the table above is what a role is,
        # and a deployment is where the two are brought back into line.
        group.permissions.set(granted)


def remove_roles(apps, schema_editor):
    # The same reverse as 0003's, and it goes as far back as 0003's does: the groups are
    # dropped rather than rewound to what they held before this migration. Rewinding
    # would mean a second copy of the previous table living in this file, where nobody
    # reviewing a role would think to look at it. Migrating backwards past here and
    # forwards again rebuilds them from whichever copy is the last one applied.
    Group = apps.get_model("auth", "Group")
    Group.objects.using(schema_editor.connection.alias).filter(name__in=ROLES).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0003_staff_roles"),
        # The migration that puts receive_stockitem and stocktake_stockitem on the
        # model's Meta. Every other app this table reads from is already pinned by 0003
        # at the migration leaving its models in their current shape.
        ("inventory", "0003_stock_adjustment_permissions"),
    ]

    operations = [
        migrations.RunPython(create_roles, remove_roles),
    ]
