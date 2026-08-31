"""The three roles again, with Support now able to read a discount code and its uses.

A new copy of the whole table rather than an edit of 0003_staff_roles or 0004, which is
what 0003's own docstring asks for: a data migration is a statement about one point in
history, and what a role is at this point has to be readable off one dict in one file.
The three files are meant to be compared side by side -- the only difference here is the
two view rights added to SUPPORT below.

Why only view, and why only Support. Creating a discount code is a decision about margin:
it is the shop choosing to give money away, and it is the same class of thing as the
sales analytics page, which no role reaches and a superuser does (core.models.SalesReport
and its permission). Nothing about the three roles that exist says who runs a campaign,
so nobody gets to -- the shop's owner does, as a superuser, until there is a marketing
role to give it to. What Support needs is the other half: a customer writes in asking why
they were charged what they were charged, and the answer is on these two pages. They read
them for the same reason they already read a payment and a refund.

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
    # customer, the stock ledger or money -- a discount code is money, which is why it
    # is not on this list either.
    CATALOGUE: {
        ("catalog", "brand"): FULL,
        ("catalog", "category"): FULL,
        ("catalog", "product"): FULL,
        ("catalog", "productimage"): FULL,
        ("catalog", "productvariant"): FULL,
    },
    # The people who pick and pack. They look a SKU up in the catalogue and never edit
    # it, they read the ledger (which is read-only for everyone, ADR 0003), they put
    # goods on the shelf, and the only thing they change about an order is how far along
    # it is. What an order cost is not their question.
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
    #
    # And, from this migration, the discount code an order carried and every redemption
    # of it. Read only: a code that has already been spent cannot be edited into
    # something else without the orders that took it becoming wrong, and the redemption
    # admin refuses a change to everybody including a superuser for that reason.
    SUPPORT: {
        ("cart", "cart"): VIEW,
        ("cart", "cartitem"): VIEW,
        ("orders", "order"): ("view", "cancel"),
        ("orders", "orderitem"): VIEW,
        ("payments", "payment"): VIEW,
        ("payments", "refund"): VIEW,
        ("promotions", "discountcode"): VIEW,
        ("promotions", "discountredemption"): VIEW,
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
    # The same reverse as 0003's and 0004's, and it goes as far back as theirs does: the
    # groups are dropped rather than rewound to what they held before this migration.
    Group = apps.get_model("auth", "Group")
    Group.objects.using(schema_editor.connection.alias).filter(name__in=ROLES).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0004_warehouse_receives_stock"),
        # The migration that creates the two models, and therefore the content types the
        # four new Permission rows are keyed on. Every other app this table reads from is
        # already pinned by 0003 at the migration leaving its models in their current shape.
        ("promotions", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(create_roles, remove_roles),
    ]
