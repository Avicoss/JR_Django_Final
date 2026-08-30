"""The button on the order page, and the two things it must never be: a link, or a way
into somebody else's order.
"""

import pytest
from django.conf import settings
from django.shortcuts import resolve_url
from django.test import Client
from django.utils.translation import override

from inventory.models import MovementKind, StockItem
from orders.models import Order, OrderStatus
from orders.tests.test_cancellation import an_order
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def cancel_url(order: Order) -> str:
    return f"/en/orders/{order.number}/cancel/"


def detail_url(order: Order) -> str:
    return f"/en/orders/{order.number}/"


def signed_in(customer: User) -> Client:
    client = Client()
    client.force_login(customer)
    return client


def test_the_owner_cancels_their_order_from_the_order_page() -> None:
    order = an_order()
    variant = order.items.get().variant

    response = signed_in(order.customer).post(cancel_url(order), follow=True)

    assert response.redirect_chain == [(detail_url(order), 302)]
    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    assert StockItem.objects.get(variant=variant).quantity_reserved == 0
    assert "Your order has been cancelled." in response.content.decode()


def test_pressing_cancel_on_a_page_that_is_out_of_date_says_so_and_changes_nothing() -> None:
    order = an_order(status=OrderStatus.SHIPPED)
    variant = order.items.get().variant

    response = signed_in(order.customer).post(cancel_url(order), follow=True)

    order.refresh_from_db()
    assert order.status == OrderStatus.SHIPPED
    assert StockItem.objects.get(variant=variant).quantity_reserved == 2
    assert "This order can no longer be cancelled." in response.content.decode()


def test_somebody_elses_order_cannot_be_cancelled_and_is_not_admitted_to_exist() -> None:
    """404 and not 403: a refusal that named the order would confirm the number is real.

    The same answer order_detail gives, and it has to be, because a customer who can
    tell "not yours" from "no such order" can walk the number space of a shop.
    """
    order = an_order()
    variant = order.items.get().variant

    response = signed_in(UserFactory.create()).post(cancel_url(order))

    assert response.status_code == 404
    order.refresh_from_db()
    assert order.status == OrderStatus.PENDING
    stock_item = StockItem.objects.get(variant=variant)
    assert stock_item.quantity_reserved == 2
    assert not stock_item.movements.filter(kind=MovementKind.RELEASE).exists()


def test_cancelling_is_not_reachable_by_following_a_link() -> None:
    # A GET that released stock would be a cancellation any crawler, link prefetch or
    # mail scanner could perform on the customer's behalf.
    order = an_order()

    response = signed_in(order.customer).get(cancel_url(order))

    assert response.status_code == 405
    order.refresh_from_db()
    assert order.status == OrderStatus.PENDING


def test_a_visitor_who_is_not_signed_in_is_sent_to_the_login_page() -> None:
    order = an_order()

    response = Client().post(cancel_url(order))

    with override("en"):
        login_url = resolve_url(settings.LOGIN_URL)
    assert response.status_code == 302
    assert response.headers["Location"].startswith(login_url)
    order.refresh_from_db()
    assert order.status == OrderStatus.PENDING


def test_the_order_page_offers_the_button_only_while_the_order_is_unpaid() -> None:
    unpaid = an_order()
    paid = an_order(status=OrderStatus.PAID)

    unpaid_page = signed_in(unpaid.customer).get(detail_url(unpaid)).content.decode()
    paid_page = signed_in(paid.customer).get(detail_url(paid)).content.decode()

    assert cancel_url(unpaid) in unpaid_page
    # A paid order is taken back by the shop, from the admin, because money goes with it.
    assert cancel_url(paid) not in paid_page
