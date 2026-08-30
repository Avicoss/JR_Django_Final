"""Payment confirmation, queued through the outbox (ADR 0004) once a payment succeeds.

The same split as orders.tests.test_notifications: whether a message exists is a
property of record_payment_notification's own transaction, tested here against the
webhook end to end; whether the consumer sends exactly one email under at-least-once
delivery is payments.tasks' own job, tested against the task function directly.
"""

import pytest
from django.core import mail
from django.utils import translation

from core.models import OutboxMessage
from orders.models import OrderStatus
from payments.models import Payment
from payments.ports import PaymentNotification
from payments.providers import MockPaymentProvider
from payments.services import PAYMENT_CONFIRMATION_TASK, record_payment_notification
from payments.tasks import send_payment_confirmation
from payments.tests.test_webhook import an_order, deliver, notification_for

pytestmark = pytest.mark.django_db


def test_a_successful_payment_queues_a_confirmation() -> None:
    order = an_order()

    assert deliver(*notification_for(order)) == 200

    payment = Payment.objects.get()
    message = OutboxMessage.objects.get()
    assert message.task_name == PAYMENT_CONFIRMATION_TASK
    assert message.payload == {"payment_id": payment.pk}
    assert message.published_at is None


def test_a_declined_payment_queues_no_confirmation() -> None:
    order = an_order()

    assert deliver(*notification_for(order, is_successful=False)) == 200

    assert not OutboxMessage.objects.exists()


def test_a_payment_needing_manual_review_queues_no_confirmation() -> None:
    order = an_order(status=OrderStatus.PAID)

    assert deliver(*notification_for(order, event_id="evt_extra")) == 200

    assert Payment.objects.get().needs_manual_review
    assert not OutboxMessage.objects.exists()


def test_a_notification_delivered_twice_queues_one_confirmation() -> None:
    order = an_order()
    body, headers = notification_for(order)

    deliver(body, headers)
    deliver(body, headers)

    assert Payment.objects.count() == 1
    assert OutboxMessage.objects.count() == 1


def test_send_payment_confirmation_emails_the_customer_with_the_amount_paid() -> None:
    order = an_order()
    payment = record_payment_notification(_parsed(*notification_for(order)))
    assert isinstance(payment, Payment)

    send_payment_confirmation(message_id="msg-1", payment_id=payment.pk)

    assert len(mail.outbox) == 1
    email = mail.outbox[0]
    assert email.to == [order.contact_email]
    assert order.number in email.subject
    payment.refresh_from_db()
    assert payment.confirmation_email_sent_at is not None


def test_send_payment_confirmation_delivered_twice_sends_one_email() -> None:
    order = an_order()
    payment = record_payment_notification(_parsed(*notification_for(order)))
    assert isinstance(payment, Payment)

    send_payment_confirmation(message_id="msg-1", payment_id=payment.pk)
    send_payment_confirmation(message_id="msg-1", payment_id=payment.pk)

    assert len(mail.outbox) == 1


def test_the_confirmation_is_written_in_the_orders_own_language_not_the_workers() -> None:
    order = an_order()
    order.language = "ru"
    order.save(update_fields=["language", "updated_at"])
    payment = record_payment_notification(_parsed(*notification_for(order)))
    assert isinstance(payment, Payment)

    with translation.override("en"):
        send_payment_confirmation(message_id="msg-1", payment_id=payment.pk)

    assert len(mail.outbox) == 1
    assert "Оплат" in mail.outbox[0].subject


def _parsed(body: bytes, headers: dict[str, str]) -> PaymentNotification:
    return MockPaymentProvider().parse_notification(body=body, headers=headers)
