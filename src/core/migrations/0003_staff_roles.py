"""The three groups the admin is operated by, and the permissions each one holds.

The table below is the whole declaration: what somebody in Support may do is read off
one dict rather than reconstructed from a sequence of add and remove calls. It lives in
this file rather than in an importable module because a data migration is a statement
about one point in history -- a table imported from application code would rewrite what
this migration did every time somebody edited that module. Changing a role means a new
migration carrying a new copy of the table, which is what makes the change reviewable.

Two things this has to get right, both of which fail quietly rather than loudly:

Permission rows are created by a post_migrate signal, and that signal fires once, after
the whole migrate run finishes -- not app by app as the migrations go past. On a fresh
database not one of the rows attached below exists yet at this point, so looking them up
would find nothing, leave three empty groups behind and report success. Nobody would
notice until somebody was hired and told the admin was broken. _create_missing_permissions
runs exactly the routine the signal will run, for the apps this migration names, before
anything is looked up; the lookups themselves use get() rather than filter(), so a row
that is still missing stops the deployment instead of thinning a role.

And a codename is unique per content type, not globally: view_order and view_orderitem
share nothing but their app. Every lookup here is keyed on the pair.
"""

from django.apps import apps as global_apps
from django.contrib.auth.management import create_permissions
from django.db import migrations

FULL = ("add", "change", "delete", "view")
VIEW = ("view",)

# Group.name is stored, and it is the row's identity: it is what get_or_create matches
# on when this runs again and what anybody looking a group up in code or in the admin
# has to type. A gettext_lazy name would resolve at write time to whichever language was
# active during migrate, so the same deployment run under two values of LANGUAGE_CODE
# would leave two groups behind and the second run would update neither. These stay
# English. Django's Group has one field and no separate label to show a person, so
# translating what the admin displays would mean a display column this task has no
# reason to add.
CATALOGUE = "Catalogue"
WAREHOUSE = "Warehouse"
SUPPORT = "Support"

# (app_label, model) -> the actions granted on it. A codename is action_model, which the
# two custom order rights follow as well, so the table reads the same way throughout.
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
    WAREHOUSE: {
        ("catalog", "product"): VIEW,
        ("catalog", "productvariant"): VIEW,
        ("inventory", "stockitem"): VIEW,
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
    """Do the post_migrate signal's work early, for the apps the table above names.

    global_apps rather than the migration's own registry on purpose: create_permissions
    reads default_permissions and Meta.permissions off the model classes and needs
    ContentType's real manager to create the content types a Permission row points at.
    Only the apps in the table are touched, so an app that migrates after this one is
    left to the signal.
    """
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
        # set(), not add(): the table above is what a role is, and a deployment is where
        # the two are brought back into line. A right somebody granted by hand in the
        # admin -- delete on an order, say -- must not outlive the next deployment, and
        # the way to widen a role is to change this table and ship it. The cost is the
        # other direction: a temporary grant made in an emergency is taken away again
        # without warning, which is the trade a declared role is worth having.
        group.permissions.set(granted)


def remove_roles(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Group.objects.using(schema_editor.connection.alias).filter(name__in=ROLES).delete()


class Migration(migrations.Migration):
    # Every app the table reads permissions from, at the migration that leaves its
    # models in their current shape: a content type is created for the model as it is
    # now, so this has to run after the last rename or removal in each of them.
    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
        ("cart", "0001_initial"),
        ("catalog", "0007_variant_and_image_timestamps"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("core", "0002_role_permissions"),
        ("inventory", "0002_stock_movement_append_only"),
        ("orders", "0010_role_permissions"),
        ("payments", "0005_refund_within_payment"),
        ("reviews", "0001_initial"),
        ("users", "0002_passwordresetrequest"),
    ]

    operations = [
        migrations.RunPython(create_roles, remove_roles),
    ]
