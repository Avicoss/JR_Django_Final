"""The button a customer presses, and the four things it refuses to do."""

import pytest
from django.conf import settings
from django.shortcuts import resolve_url
from django.test import Client
from django.utils.translation import override

from orders.models import Order, OrderStatus
from orders.tests.factories import OrderFactory
from payments.models import Payment, PaymentAttempt
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def pay_url(order: Order) -> str:
    return f"/en/orders/{order.number}/pay/"


def a_customer_with_an_order(status: str = OrderStatus.PENDING) -> tuple[Client, Order, User]:
    customer = UserFactory.create()
    client = Client()
    client.force_login(customer)
    return client, OrderFactory.create(customer=customer, status=status), customer


def test_pressing_pay_sends_the_customer_to_the_gateway() -> None:
    client, order, _ = a_customer_with_an_order()

    response = client.post(pay_url(order))

    assert response.status_code == 302
    # The mock hosts no payment page, so the address it hands back is the return address
    # it was given. What this pins is that the view follows the driver rather than
    # deciding for itself where a paying customer goes.
    assert response.headers["Location"].endswith(f"/en/orders/{order.number}/")
    # An intent is not a payment. Nothing goes in the payments table until a gateway
    # says money moved; what is written is the attempt, and only so that pressing the
    # button again finds it.
    assert Payment.objects.count() == 0
    assert PaymentAttempt.objects.filter(order=order, resolved_at__isnull=True).count() == 1


def test_the_order_page_offers_the_button_only_while_the_order_is_unpaid() -> None:
    client, awaiting, customer = a_customer_with_an_order()
    settled = OrderFactory.create(customer=customer, status=OrderStatus.PAID)

    # The /en/ prefix is what pins the language of the sentence asserted below.
    unpaid_page = client.get(f"/en/orders/{awaiting.number}/").content.decode()
    paid_page = client.get(f"/en/orders/{settled.number}/").content.decode()

    assert "Pay for this order" in unpaid_page
    assert "Pay for this order" not in paid_page


def test_paying_an_order_that_is_not_awaiting_payment_only_sends_the_customer_back() -> None:
    client, order, _ = a_customer_with_an_order(status=OrderStatus.CANCELLED)

    response = client.post(pay_url(order))

    assert response.status_code == 302
    assert response.headers["Location"] == f"/en/orders/{order.number}/"


def test_somebody_elses_order_cannot_be_paid_for_and_is_not_confirmed_to_exist() -> None:
    client, _, _ = a_customer_with_an_order()
    not_mine = OrderFactory.create()

    assert client.post(pay_url(not_mine)).status_code == 404


def test_an_order_that_does_not_exist_answers_the_same_way() -> None:
    client, _, _ = a_customer_with_an_order()

    assert client.post("/en/orders/ZZZZZ-99999/pay/").status_code == 404


def test_a_visitor_who_is_not_signed_in_is_sent_to_the_login_page() -> None:
    order = OrderFactory.create()

    response = Client().post(pay_url(order))

    with override("en"):
        assert response.headers["Location"].startswith(resolve_url(settings.LOGIN_URL))


def test_the_button_is_a_post_because_a_browser_may_prefetch_a_link() -> None:
    client, order, _ = a_customer_with_an_order()

    assert client.get(pay_url(order)).status_code == 405
