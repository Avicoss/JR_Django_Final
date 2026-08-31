"""Every registered admin answers 200 for a staff user, and none of them does one query
per row.

Walking django.contrib.admin.site._registry rather than listing models by hand, so a
model registered later is covered without anybody remembering to add it here. The
property under test is exactly the one section 9 of the conventions asks for: a
changelist's query count does not grow with the number of rows on it. A fixed number
would be the wrong assertion -- it would break the day a column is added for a good
reason -- so this compares the same page against itself with more rows behind it.
"""

import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
from django.apps import apps as django_apps
from django.conf import settings
from django.contrib import admin
from django.db import connection, models
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cart.models import Cart
from cart.tests.factories import AnonymousCartFactory, CartItemFactory, CustomerCartFactory
from catalog.models import Brand, Category, Product, ProductVariant
from catalog.tests.factories import (
    BrandFactory,
    CategoryFactory,
    ProductFactory,
    ProductVariantFactory,
)
from core.models import OutboxMessage
from inventory.models import MovementKind, StockItem, StockMovement
from inventory.services import record_movement
from orders.models import Order
from orders.tests.factories import OrderFactory
from payments.models import Payment, Refund, UnmatchedNotification
from payments.tests.factories import PaymentFactory
from promotions.models import DiscountCode, DiscountRedemption
from promotions.tests.factories import DiscountCodeFactory, DiscountRedemptionFactory
from reviews.models import Review
from reviews.tests.factories import ReviewFactory
from users.models import Address, User
from users.tests.factories import AddressFactory, UserFactory

pytestmark = pytest.mark.django_db


def _add_unmatched_notifications(count: int) -> None:
    for _ in range(count):
        UnmatchedNotification.objects.create(
            provider_event_id=str(uuid.uuid4()),
            provider_payment_id="mockpay_unmatched",
            order_number="ORD-00000",
            amount="100.00",
            currency="UAH",
            is_successful=True,
            reason="unknown_order",
        )


def _add_refunds(count: int) -> None:
    # One refund per payment (payments.models.Refund.Meta), so each row needs its own.
    for _ in range(count):
        payment = PaymentFactory.create()
        Refund.objects.create(
            payment=payment,
            amount=payment.amount,
            currency=payment.currency,
            provider_refund_id=str(uuid.uuid4()),
        )


def _add_outbox_messages(count: int) -> None:
    for _ in range(count):
        OutboxMessage.objects.create(task_name="test.admin_registry_guard", payload={})


def _add_stock(count: int) -> None:
    # One receipt against a fresh variant is one StockItem row and one StockMovement
    # row, so this seeds both admins from the same call.
    for _ in range(count):
        record_movement(ProductVariantFactory.create(), MovementKind.RECEIPT, 5, note="restock")


def _add_carts(count: int) -> None:
    # Half owned by an account, half anonymous: an anonymous cart's customer_id is
    # already known to be null from the row itself, so a query that only ever seeded
    # anonymous carts would never exercise the join the owner column actually needs.
    for index in range(count):
        cart = CustomerCartFactory.create() if index % 2 else AnonymousCartFactory.create()
        CartItemFactory.create_batch(2, cart=cart)


# What creates rows for a model this admin registry does not already know how to seed
# via a plain factory-boy factory. Every registered model must have an entry either
# here or be reachable through ADD_ROWS below with .create_batch.
ADD_ROWS: dict[type[models.Model], Callable[[int], object]] = {
    Category: lambda count: CategoryFactory.create_batch(count),
    Brand: lambda count: BrandFactory.create_batch(count),
    Product: lambda count: ProductFactory.create_batch(count),
    ProductVariant: lambda count: ProductVariantFactory.create_batch(count),
    Order: lambda count: OrderFactory.create_batch(count),
    Payment: lambda count: PaymentFactory.create_batch(count),
    UnmatchedNotification: _add_unmatched_notifications,
    Refund: _add_refunds,
    Review: lambda count: ReviewFactory.create_batch(count),
    User: lambda count: UserFactory.create_batch(count),
    Address: lambda count: AddressFactory.create_batch(count),
    OutboxMessage: _add_outbox_messages,
    StockItem: _add_stock,
    StockMovement: _add_stock,
    Cart: _add_carts,
    DiscountCode: lambda count: DiscountCodeFactory.create_batch(count),
    DiscountRedemption: lambda count: DiscountRedemptionFactory.create_batch(count),
}


def _local_app_labels() -> set[str]:
    """This repository's own apps, not a third-party's.

    Derived from where an app's code lives rather than named by hand: a package under
    src/ is this shop's; one under site-packages -- axes, django_celery_beat, the JWT
    blacklist -- registers its own admin pages for its own tables, and auditing those
    is not this task's job. A hardcoded list of app names would need updating every
    time a new local app appeared; this does not, because a new app under src/ is
    already inside the boundary the day it is created.
    """
    src_root = (settings.BASE_DIR / "src").resolve()
    return {
        app_config.label
        for app_config in django_apps.get_app_configs()
        if Path(app_config.path).resolve().is_relative_to(src_root)
    }


def _locally_registered_models() -> set[type[models.Model]]:
    local_app_labels = _local_app_labels()
    assert local_app_labels, "no app under src/ was found -- the app filter matches nothing"
    return {model for model in admin.site._registry if model._meta.app_label in local_app_labels}


def test_every_registered_admin_is_covered_by_this_guard() -> None:
    """The guard below is only as good as ADD_ROWS. This is what catches a gap in it."""
    registered = _locally_registered_models()
    assert registered <= set(ADD_ROWS), (
        f"{registered - set(ADD_ROWS)} are registered in the admin with no way to seed "
        "rows for them here -- add an entry to ADD_ROWS in this file."
    )


def test_every_registered_changelist_answers_200_without_a_query_per_row(
    admin_client: Client,
) -> None:
    for model in _locally_registered_models():
        add_rows = ADD_ROWS[model]
        url = reverse(f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist")

        add_rows(3)
        with CaptureQueriesContext(connection) as few_rows:
            first_response = admin_client.get(url)
        assert first_response.status_code == 200, model._meta.label

        add_rows(3)
        with CaptureQueriesContext(connection) as more_rows:
            second_response = admin_client.get(url)
        assert second_response.status_code == 200, model._meta.label

        assert len(more_rows) <= len(few_rows), (
            f"{model._meta.label}'s changelist ran {len(more_rows)} queries for twice "
            f"as many rows as the {len(few_rows)} it ran before -- a column in "
            "list_display is crossing a join without select_related/prefetch_related."
        )
