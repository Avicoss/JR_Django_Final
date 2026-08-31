"""What each of the three staff roles reaches in the admin, and what it is refused.

Task 6.3's sweep, the third of the family test_admin_registry.py and test_api_permissions.py
belong to, and deliberately in one file for the same reason: the property is a property
of the admin as a whole -- that a catalogue editor cannot read turnover, that nobody but
a superuser can delete an accounting record -- and a table kept in one place is a table
somebody extends when they register the next model.

What each role may open is written out below rather than read back from the groups. A
list derived from the thing under test agrees with it however wrong it becomes; these
two have to be compared by a person, which is the whole point of writing them twice.

Refused means 403 throughout. A change list a role may not read must say no, not answer
200 with nothing on it -- an empty page is indistinguishable from a shop with no orders.
"""

from importlib import import_module

import pytest
from django.apps import apps as global_apps
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection, models
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, RequestFactory
from django.urls import reverse

from cart.models import Cart
from catalog.models import Brand, Category, Product, ProductVariant
from catalog.tests.factories import ProductFactory, ProductVariantFactory
from core.models import OutboxMessage
from core.tests.test_admin_registry import _locally_registered_models
from inventory.models import MovementKind, StockItem, StockMovement
from inventory.services import record_movement
from orders.models import Order, OrderItem, OrderStatus
from orders.tests.factories import OrderFactory
from payments.models import Payment, Refund, UnmatchedNotification
from promotions.models import DiscountCode, DiscountRedemption
from reviews.models import Review
from users.models import Address, User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

CATALOGUE = "Catalogue"
WAREHOUSE = "Warehouse"
SUPPORT = "Support"
ROLES = [CATALOGUE, WAREHOUSE, SUPPORT]

ANALYTICS_URL = "/admin/analytics/"
INDEX_URL = "/admin/"

# The two actions that put goods on the shelf. They are offered on the catalogue's own
# variant list, because that is the only list holding a variant the warehouse has never
# stocked, so which role they belong to is a question this file has to answer rather
# than one the page they sit on answers for it.
STOCK_ACTIONS = {
    "receive_stock_for_selected_variants",
    "record_stocktake_for_selected_variants",
}

# The change lists each role is meant to open. Models that appear in the admin only as
# an inline -- OrderItem, CartItem, ProductImage -- have no change list of their own and
# are covered by the pages that embed them.
READABLE: dict[str, set[type[models.Model]]] = {
    CATALOGUE: {Brand, Category, Product, ProductVariant},
    WAREHOUSE: {Order, Product, ProductVariant, StockItem, StockMovement},
    SUPPORT: {
        Address,
        Cart,
        DiscountCode,
        DiscountRedemption,
        Order,
        Payment,
        Refund,
        Review,
        User,
    },
}

# Registered in the admin and given to no role, on purpose. The outbox is the delivery
# machinery behind every side effect (ADR 0004) and reads as noise to anybody who is not
# debugging one; an unmatched notification is money the gateway reported against nothing
# this shop sold, which needs somebody who can see the payments beside it. Whoever
# registers the next model has to come here and say which of the two it is.
SUPERUSER_ONLY: set[type[models.Model]] = {OutboxMessage, UnmatchedNotification}

# Records a role may read and no role may destroy: an order and its lines are the shop's
# record of a sale, a payment and a refund are its record of money, and the stock ledger
# is append-only by ADR 0003. A delete right on any of them is a defect whatever the
# role, so this is swept rather than argued about one model at a time.
ACCOUNTING: set[type[models.Model]] = {
    DiscountRedemption,
    Order,
    OrderItem,
    Payment,
    Refund,
    StockItem,
    StockMovement,
}


def _staff_in(role: str) -> User:
    member: User = UserFactory.create(is_staff=True)
    member.groups.add(Group.objects.get(name=role))
    return member


def _signed_in_as(role: str) -> Client:
    client = Client()
    client.force_login(_staff_in(role))
    return client


def _a_superuser() -> Client:
    client = Client()
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    return client


def _changelist_url(model: type[models.Model]) -> str:
    return reverse(f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist")


def _permissions_by_group() -> dict[str, set[str]]:
    return {
        group.name: {
            f"{permission.content_type.app_label}.{permission.codename}"
            for permission in group.permissions.all()
        }
        for group in Group.objects.prefetch_related("permissions__content_type")
    }


@pytest.mark.parametrize("role", ROLES)
def test_a_role_opens_the_change_lists_it_is_given_and_is_refused_every_other(role: str) -> None:
    client = _signed_in_as(role)

    for model in _locally_registered_models():
        expected = 200 if model in READABLE[role] else 403

        assert client.get(_changelist_url(model)).status_code == expected, model._meta.label


@pytest.mark.parametrize("role", ROLES)
def test_no_role_reaches_the_sales_analytics_page(role: str) -> None:
    """Turnover, average order value and the products that sell are the shop's
    commercial position. Being staff is what the page used to ask for and is what all
    three of these people are.
    """
    assert _signed_in_as(role).get(ANALYTICS_URL).status_code == 403


def test_a_superuser_still_reaches_the_sales_analytics_page() -> None:
    assert _a_superuser().get(ANALYTICS_URL).status_code == 200


@pytest.mark.parametrize("role", ROLES)
def test_the_analytics_link_is_absent_from_the_index_of_a_role_that_may_not_open_it(
    role: str,
) -> None:
    response = _signed_in_as(role).get(INDEX_URL)

    assert response.status_code == 200
    assert ANALYTICS_URL not in response.content.decode()


def test_no_group_grants_delete_on_an_accounting_record() -> None:
    granted = {
        (permission.content_type.app_label, permission.codename)
        for group in Group.objects.prefetch_related("permissions__content_type")
        for permission in group.permissions.all()
    }

    deletable = {
        model._meta.label
        for model in ACCOUNTING
        if (model._meta.app_label, f"delete_{model._meta.model_name}") in granted
    }

    assert deletable == set(), f"{deletable} can be deleted by a group that holds a role"


def test_every_model_in_the_admin_is_given_to_a_role_or_deliberately_to_nobody() -> None:
    """A model no role can touch is either right or forgotten, and only a person can say
    which. This is what makes them say it.
    """
    registered = _locally_registered_models()
    given_to_a_role = set[type[models.Model]]().union(*READABLE.values())

    assert registered - given_to_a_role - SUPERUSER_ONLY == set(), (
        "registered in the admin and reachable by nobody -- add it to a role in the "
        "roles migration and to READABLE here, or to SUPERUSER_ONLY to say it is meant "
        "to stay a superuser's"
    )
    assert registered >= SUPERUSER_ONLY, "SUPERUSER_ONLY names a model the admin no longer has"


def test_the_roles_have_their_permissions_after_a_migration_from_zero() -> None:
    """The trap the roles migration exists to avoid, reproduced.

    Permission rows are written by a post_migrate signal that fires once the whole
    migrate run has finished, not app by app as the migrations go past, so a data
    migration asking for them runs before a single one exists. Looked up with filter()
    that leaves three empty groups behind and reports success; looked up with get() it
    stops the deployment. Either way the roles are not what this file says they are.

    Every other test here reads groups that a real migration from zero already created,
    so between them they would notice -- for as long as somebody keeps writing tests
    that ask the groups for something. This asks directly instead: auth_permission and
    django_content_type are emptied, the migration is unapplied and applied again, and
    the groups have to come back holding exactly what they held. Compared against their
    own contents rather than a second copy of the table, because what has to be true is
    that the two databases agree -- and because two empty sets agree too, that case is
    refused on its own line.
    """
    before = _permissions_by_group()
    assert set(before) == {CATALOGUE, WAREHOUSE, SUPPORT}

    executor = MigrationExecutor(connection)
    executor.migrate([("core", "0001_initial")])
    Group.objects.all().delete()
    Permission.objects.all().delete()
    ContentType.objects.all().delete()
    ContentType.objects.clear_cache()

    executor.loader.build_graph()
    executor.migrate([("core", "0005_support_reads_discount_codes")])
    ContentType.objects.clear_cache()

    after = _permissions_by_group()
    assert after == before
    assert all(after.values()), f"a role was created holding nothing: {after}"


def test_running_the_roles_again_takes_back_a_right_somebody_added_by_hand() -> None:
    """Idempotency, in the direction this project chose: the table in the migration is
    what a role is, and running it again restores that set rather than leaving an edit
    alone. A right granted in the admin -- here exactly the one the sweep above forbids
    -- does not outlive the next run of it, and the way to widen a role is to change the
    table and ship it. Nothing is duplicated either: the group is matched on its name.
    """
    support = Group.objects.get(name=SUPPORT)
    declared = _permissions_by_group()[SUPPORT]
    delete_order = Permission.objects.get(
        content_type=ContentType.objects.get_for_model(Order), codename="delete_order"
    )
    support.permissions.add(delete_order)

    roles = import_module("core.migrations.0005_support_reads_discount_codes")
    with connection.schema_editor() as schema_editor:
        roles.create_roles(global_apps, schema_editor)

    assert Group.objects.filter(name=SUPPORT).count() == 1
    assert _permissions_by_group()[SUPPORT] == declared


def _actions_offered_to(role: str, model: type[models.Model]) -> set[str]:
    request = RequestFactory().get(_changelist_url(model))
    request.user = _staff_in(role)
    return set(admin.site._registry[model].get_actions(request))


def _order_actions_offered_to(role: str) -> set[str]:
    return _actions_offered_to(role, Order)


def test_the_warehouse_moves_an_order_along_and_support_is_the_one_that_stops_it() -> None:
    """The two roles hold the same view_order and differ only here, which is why neither
    edge of the state machine is reachable through change_order (ADR 0010).
    """
    assert _order_actions_offered_to(WAREHOUSE) == {
        "mark_selected_orders_shipped",
        "mark_selected_orders_delivered",
    }
    assert _order_actions_offered_to(SUPPORT) == {"cancel_selected_orders"}
    assert _order_actions_offered_to(CATALOGUE) == set()


def test_support_cancelling_an_order_from_the_list_actually_cancels_it() -> None:
    order = OrderFactory.create(status=OrderStatus.PENDING)

    _signed_in_as(SUPPORT).post(
        _changelist_url(Order),
        {"action": "cancel_selected_orders", "_selected_action": [str(order.pk)]},
    )

    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED


def test_the_warehouse_posting_the_cancel_action_leaves_the_order_where_it_was() -> None:
    """Not offered the action is not the same as refused it: the button is gone from the
    page, and this is the request somebody makes anyway. The status code says nothing
    here -- Django answers a rejected action and a performed one with the same redirect
    back to the list -- so the order itself is what is asserted, against the test above
    it, which posts the identical body as support and finds the order cancelled.
    """
    order = OrderFactory.create(status=OrderStatus.PENDING)

    _signed_in_as(WAREHOUSE).post(
        _changelist_url(Order),
        {"action": "cancel_selected_orders", "_selected_action": [str(order.pk)]},
    )

    order.refresh_from_db()
    assert order.status == OrderStatus.PENDING


def test_a_view_grant_on_the_stock_ledger_is_not_a_way_to_write_to_it() -> None:
    """StockItemAdmin.has_change_permission returns False for everybody, superusers
    included (ADR 0003). Granting the warehouse view_stockitem must not route around it.
    """
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 5, note="restock")
    stock_item = StockItem.objects.get(variant=variant)
    url = reverse("admin:inventory_stockitem_change", args=[stock_item.pk])
    client = _signed_in_as(WAREHOUSE)

    assert client.get(url).status_code == 200
    assert client.post(url, {"quantity_on_hand": 999}).status_code == 403
    stock_item.refresh_from_db()
    assert stock_item.quantity_on_hand == 5


def test_the_catalogue_adds_a_product_where_the_warehouse_may_only_look_one_up() -> None:
    url = reverse("admin:catalog_product_add")

    assert _signed_in_as(CATALOGUE).get(url).status_code == 200
    assert _signed_in_as(WAREHOUSE).get(url).status_code == 403


def test_support_reads_a_review_without_being_able_to_rewrite_what_it_says() -> None:
    """Moderation is change_review, and every field on that admin is read-only, so the
    grant buys the two actions and nothing about the customer's words.
    """
    review_admin = admin.site._registry[Review]
    request = RequestFactory().get(_changelist_url(Review))
    request.user = _staff_in(SUPPORT)

    assert set(review_admin.get_actions(request)) == {
        "publish_selected_reviews",
        "reject_selected_reviews",
    }
    assert set(review_admin.get_readonly_fields(request)) >= {"body", "rating", "status"}


def test_only_the_warehouse_is_offered_the_two_stock_actions() -> None:
    """Both live on the catalogue's variant list and neither is the catalogue's.

    view_productvariant is all the warehouse holds on that model, and it is enough:
    Django offers and runs an action on the strength of the action's own permissions,
    not of a change right on the model whose list it appears under. The catalogue holds
    every right on the model and is offered neither, which is the same fact from the
    other side.
    """
    assert _actions_offered_to(WAREHOUSE, ProductVariant) == STOCK_ACTIONS
    assert _actions_offered_to(CATALOGUE, ProductVariant) & STOCK_ACTIONS == set()
    assert _actions_offered_to(SUPPORT, ProductVariant) & STOCK_ACTIONS == set()


def test_the_warehouse_receiving_a_delivery_from_the_list_actually_puts_it_on_the_shelf() -> None:
    variant = ProductVariantFactory.create()

    _signed_in_as(WAREHOUSE).post(
        _changelist_url(ProductVariant),
        {
            "action": "receive_stock_for_selected_variants",
            "_selected_action": [str(variant.pk)],
            "apply": "1",
            "quantity": "10",
        },
    )

    assert StockItem.objects.get(variant=variant).quantity_on_hand == 10


@pytest.mark.parametrize("role", [CATALOGUE, SUPPORT])
def test_a_role_without_the_stock_rights_posting_the_action_puts_nothing_on_the_shelf(
    role: str,
) -> None:
    """Not offered the action is not the same as refused it, so this is the request
    somebody makes anyway -- the identical body the test above it posts as the warehouse.
    """
    variant = ProductVariantFactory.create()

    _signed_in_as(role).post(
        _changelist_url(ProductVariant),
        {
            "action": "receive_stock_for_selected_variants",
            "_selected_action": [str(variant.pk)],
            "apply": "1",
            "quantity": "10",
        },
    )

    assert not StockItem.objects.filter(variant=variant).exists()


@pytest.mark.parametrize("role", [CATALOGUE, SUPPORT])
def test_a_role_without_the_stock_rights_posting_a_stocktake_moves_no_counter(role: str) -> None:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 6, note="opening balance")

    _signed_in_as(role).post(
        _changelist_url(ProductVariant),
        {
            "action": "record_stocktake_for_selected_variants",
            "_selected_action": [str(variant.pk)],
            "apply": "1",
            "counted_quantity": "0",
        },
    )

    assert StockItem.objects.get(variant=variant).quantity_on_hand == 6
    assert StockMovement.objects.filter(stock_item__variant=variant).count() == 1


def test_the_catalogue_takes_a_product_off_the_shop_and_the_warehouse_cannot() -> None:
    """Deactivating asks for change_product and nothing narrower, because it is the same
    tick box the catalogue already has on the change page, applied to a selection.
    """
    catalogue_took_it_off = ProductFactory.create(is_active=True)
    warehouse_tried = ProductFactory.create(is_active=True)
    body = {"action": "deactivate_selected_products"}

    _signed_in_as(CATALOGUE).post(
        _changelist_url(Product), {**body, "_selected_action": [str(catalogue_took_it_off.pk)]}
    )
    _signed_in_as(WAREHOUSE).post(
        _changelist_url(Product), {**body, "_selected_action": [str(warehouse_tried.pk)]}
    )

    catalogue_took_it_off.refresh_from_db()
    warehouse_tried.refresh_from_db()
    assert catalogue_took_it_off.is_active is False
    assert warehouse_tried.is_active is True


def test_the_catalogue_puts_a_product_back_on_the_shop() -> None:
    product = ProductFactory.create(is_active=False)

    _signed_in_as(CATALOGUE).post(
        _changelist_url(Product),
        {"action": "activate_selected_products", "_selected_action": [str(product.pk)]},
    )

    product.refresh_from_db()
    assert product.is_active is True
