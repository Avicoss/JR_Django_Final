"""One open attempt per order, which is what stops a customer being charged twice.

A gateway is idempotent on the key it is given, so pressing Pay again has to send the
key the first press drew. That means the key outlives its request, which means a row,
and the partial unique index on that row is what makes "one open attempt" a fact rather
than an intention. Everything here is about that one guarantee and the one thing it must
not break: a customer whose card was declined has to be able to try again.
"""

import threading

import pytest
from django.db import IntegrityError, connection
from django.test import Client

from orders.models import Order, OrderStatus
from orders.tests.factories import OrderFactory
from payments.models import PaymentAttempt
from payments.providers import MockPaymentProvider
from payments.services import record_payment_notification, start_payment
from payments.tests.test_webhook import an_order, notification_for
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

A_RETURN_URL = "https://shop.example/en/orders/"


def intent_for(order: Order) -> str:
    return start_payment(order, return_url=A_RETURN_URL).provider_payment_id


def deliver_to(order: Order, *, event_id: str, is_successful: bool) -> None:
    body, headers = notification_for(order, event_id=event_id, is_successful=is_successful)
    record_payment_notification(
        MockPaymentProvider().parse_notification(body=body, headers=headers)
    )


def test_pressing_pay_twice_opens_one_payment_at_the_gateway() -> None:
    order = OrderFactory.create()

    first = intent_for(order)
    second = intent_for(order)

    # The same key went out both times, so the gateway handed back the payment it had
    # already opened. Two different keys would be two payments the customer could pay.
    assert first == second
    assert PaymentAttempt.objects.count() == 1


def test_two_presses_of_the_button_leave_one_attempt() -> None:
    client = Client()
    customer = UserFactory.create()
    client.force_login(customer)
    order = OrderFactory.create(customer=customer)
    pay_url = f"/en/orders/{order.number}/pay/"

    first = client.post(pay_url)
    second = client.post(pay_url)

    assert (first.status_code, second.status_code) == (302, 302)
    assert PaymentAttempt.objects.filter(order=order).count() == 1


def test_a_declined_payment_lets_the_customer_open_a_new_attempt() -> None:
    # The reason the index is partial. A plain unique index on the order would let this
    # customer open one payment ever, so a declined card would end the sale.
    order = an_order()
    declined_key = intent_for(order)

    deliver_to(order, event_id="evt_declined", is_successful=False)
    retried_key = intent_for(order)

    assert retried_key != declined_key
    assert PaymentAttempt.objects.filter(order=order).count() == 2
    assert PaymentAttempt.objects.filter(order=order, resolved_at__isnull=True).count() == 1
    order.refresh_from_db()
    assert order.status == OrderStatus.PENDING


def test_a_notification_closes_the_attempt_it_was_sent_about() -> None:
    order = an_order()
    intent_for(order)

    deliver_to(order, event_id="evt_paid", is_successful=True)

    assert PaymentAttempt.objects.filter(order=order, resolved_at__isnull=True).count() == 0
    assert PaymentAttempt.objects.get(order=order).resolved_at is not None


def test_two_orders_of_one_customer_each_get_their_own_attempt() -> None:
    # The index is per order, not per customer: somebody paying for two orders in two
    # tabs is doing something ordinary.
    customer = UserFactory.create()
    first, second = (OrderFactory.create(customer=customer) for _ in range(2))

    intent_for(first)
    intent_for(second)

    assert PaymentAttempt.objects.filter(resolved_at__isnull=True).count() == 2


@pytest.mark.django_db(transaction=True)
def test_two_simultaneous_presses_still_open_one_payment() -> None:
    # The half of the guarantee the lookup cannot give: both threads are past it before
    # either commits, and what refuses the second is the partial index.
    order = OrderFactory.create()
    both_ready = threading.Barrier(2)
    keys: list[str] = []

    def press_pay() -> None:
        try:
            both_ready.wait(timeout=30)
            keys.append(intent_for(order))
        finally:
            connection.close()

    threads = [threading.Thread(target=press_pay) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not any(thread.is_alive() for thread in threads), "a press never finished"
    assert PaymentAttempt.objects.count() == 1
    # Both customers' tabs were sent to the same payment, so only one of them can be paid.
    assert keys[0] == keys[1]


@pytest.mark.django_db(transaction=True)
def test_a_refusal_that_is_not_the_open_attempt_one_is_not_swallowed() -> None:
    # transaction=True so that the block inside start_payment really commits: the
    # foreign key below is deferred, so under the suite's usual wrapping transaction
    # it would not be checked until the test itself ended.
    # The catch is by constraint name out of psycopg's diagnostics rather than by
    # exception type, so that "this order already has an attempt open" cannot quietly
    # start meaning "something in this table refused a write". Here the order the
    # attempt would point at is gone, which is a foreign key refusal and nothing to do
    # with pressing the button twice.
    order = OrderFactory.create()
    Order.objects.filter(pk=order.pk).delete()

    with pytest.raises(IntegrityError):
        intent_for(order)
