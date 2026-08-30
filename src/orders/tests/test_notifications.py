"""Order confirmation and admin notification, queued through the outbox (ADR 0004).

Placing an order and sending its emails are two different guarantees. The first half --
that a message exists after a commit and does not after a rollback -- is what
place_order buys by calling enqueue_message inside its own transaction; the second half
-- that the consumer sends exactly one email no matter how many times the same message
is delivered -- is orders.tasks' own job, and is tested here against the task functions
directly rather than through the dispatcher, which core.tests.test_outbox already
covers on its own.
"""

import pytest
from django.core import mail
from django.template.defaultfilters import floatformat
from django.utils import translation
from pytest_django.fixtures import Settings

from core.models import OutboxMessage
from orders import services
from orders.models import Order
from orders.services import (
    ADMIN_ORDER_NOTIFICATION_TASK,
    ORDER_CONFIRMATION_TASK,
    new_idempotency_key,
    place_order,
)
from orders.tasks import send_admin_order_notification, send_order_confirmation
from orders.tests.test_checkout import DELIVERY, SHIPPING_METHOD, a_cart_of, a_variant
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def _place_an_order() -> Order:
    customer = UserFactory.create()
    cart = a_cart_of(customer, (a_variant(), 2))
    return place_order(
        cart=cart,
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=SHIPPING_METHOD,
    )


def test_placing_an_order_queues_a_confirmation_and_an_admin_notification() -> None:
    order = _place_an_order()

    messages = {message.task_name: message for message in OutboxMessage.objects.all()}
    assert set(messages) == {ORDER_CONFIRMATION_TASK, ADMIN_ORDER_NOTIFICATION_TASK}
    for message in messages.values():
        assert message.payload == {"order_id": order.pk}
        # The dispatcher, not place_order, is what talks to the broker (ADR 0004): the
        # row exists the moment the checkout commits, and nothing here has published it.
        assert message.published_at is None


def test_a_failure_inside_the_checkout_transaction_leaves_no_notification_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def clear_cart_that_fails(cart: object) -> None:
        raise RuntimeError("something went wrong after the order and its lines were written")

    monkeypatch.setattr(services, "clear_cart", clear_cart_that_fails)
    customer = UserFactory.create()
    cart = a_cart_of(customer, (a_variant(), 1))

    with pytest.raises(RuntimeError):
        place_order(
            cart=cart,
            customer=customer,
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=SHIPPING_METHOD,
        )

    assert not OutboxMessage.objects.exists()


def test_send_order_confirmation_emails_the_customer_with_the_orders_own_snapshot() -> None:
    order = _place_an_order()

    send_order_confirmation(message_id="msg-1", order_id=order.pk)

    assert len(mail.outbox) == 1
    email = mail.outbox[0]
    assert email.to == [order.contact_email]
    assert order.number in email.subject
    item = order.items.get()
    assert item.product_name in email.body
    assert order.shipping_method_name in email.body
    assert floatformat(order.total_price, "0g") in email.body
    order.refresh_from_db()
    assert order.confirmation_email_sent_at is not None


def test_send_order_confirmation_delivered_twice_sends_one_email() -> None:
    order = _place_an_order()

    send_order_confirmation(message_id="msg-1", order_id=order.pk)
    send_order_confirmation(message_id="msg-1", order_id=order.pk)

    assert len(mail.outbox) == 1


def test_the_confirmation_is_written_in_the_orders_own_language_not_the_workers() -> None:
    customer = UserFactory.create()
    with translation.override("ru"):
        cart = a_cart_of(customer, (a_variant(), 1))
        order = place_order(
            cart=cart,
            customer=customer,
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=SHIPPING_METHOD,
        )
    assert order.language == "ru"

    # The worker has "en" active, the way it would after startup with no request ever
    # having run in this process. The email still comes out in Russian, because the
    # task reads order.language rather than translation.get_language().
    with translation.override("en"):
        send_order_confirmation(message_id="msg-1", order_id=order.pk)

    assert len(mail.outbox) == 1
    assert "Заказ" in mail.outbox[0].subject


def test_send_admin_order_notification_emails_the_configured_address_once(
    settings: Settings,
) -> None:
    order = _place_an_order()

    send_admin_order_notification(message_id="msg-2", order_id=order.pk)
    send_admin_order_notification(message_id="msg-2", order_id=order.pk)

    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [settings.SHOP_ADMIN_EMAIL]
    order.refresh_from_db()
    assert order.admin_notification_sent_at is not None
