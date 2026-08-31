"""Sending money back, and the two ways that must never happen twice.

The shop's half is one unique index: a refund row is written after the gateway has
agreed, so a repeat is a repeated INSERT and PostgreSQL refuses it. The gateway's half is
a key derived from the payment rather than drawn, so a call whose answer was lost asks
for the same refund again instead of a second one. Both are exercised here, including
with two deliveries of the same message running at the same instant.

The other half of the file is the case that is not an accident: a gateway that refuses.
The order stays cancelled -- by then it has committed, the goods are back on the shelf
and the customer has been told -- and what is left is money the shop is holding for
something it did not sell, which is the flag Payment already carries for exactly that.
"""

import threading
from decimal import Decimal

import pytest
from django.core import mail
from django.db import IntegrityError, connection
from django.utils import translation

from core.models import OutboxMessage
from core.money import Money
from orders.models import Order, OrderStatus
from orders.services import REFUND_CANCELLED_ORDER_TASK, cancel_order
from orders.tests.test_cancellation import an_order
from payments import services
from payments.models import Payment, PaymentStatus, Refund
from payments.ports import PaymentProvider, RefundRejected
from payments.providers import MockPaymentProvider
from payments.services import (
    REFUND_CONFIRMATION_TASK,
    refund_idempotency_key,
    refund_order,
    refund_payment,
)
from payments.tasks import refund_cancelled_order, send_refund_confirmation
from payments.tests.factories import PaymentFactory

pytestmark = pytest.mark.django_db


class RefusingProvider(MockPaymentProvider):
    """A gateway that will not send back the payments it was told to refuse.

    Real ones do this: an acquirer past its window, a card that no longer exists, a
    balance the merchant account cannot cover.
    """

    def __init__(self, *refused: str) -> None:
        # No argument means every refund is refused; naming one refuses that one.
        self.refused = refused

    def refund(self, *, provider_payment_id: str, amount: Money, idempotency_key: str) -> str:
        if not self.refused or provider_payment_id in self.refused:
            raise RefundRejected("The acquirer declined the refund.")
        return super().refund(
            provider_payment_id=provider_payment_id,
            amount=amount,
            idempotency_key=idempotency_key,
        )


class CountingProvider(MockPaymentProvider):
    """Counts what the gateway was actually asked, which is what a customer is charged on."""

    def __init__(self) -> None:
        self.keys: list[str] = []

    def refund(self, *, provider_payment_id: str, amount: Money, idempotency_key: str) -> str:
        self.keys.append(idempotency_key)
        return super().refund(
            provider_payment_id=provider_payment_id,
            amount=amount,
            idempotency_key=idempotency_key,
        )


def use_provider(monkeypatch: pytest.MonkeyPatch, provider: PaymentProvider) -> None:
    # Patched where payments.services looks it up rather than in the settings, so the
    # one instance below counts every call made through the whole test.
    monkeypatch.setattr(services, "get_payment_provider", lambda: provider)


def a_cancelled_paid_order() -> tuple[Order, Payment]:
    """An order that was paid and has since been cancelled by the shop, as staff leave it."""
    order = an_order(status=OrderStatus.PAID)
    payment = PaymentFactory.create(order=order)
    assert cancel_order(order.pk) is True
    return order, payment


def test_cancelling_a_paid_order_sends_the_payment_back_in_full() -> None:
    order, payment = a_cancelled_paid_order()

    refund_order(order.pk)

    refund = Refund.objects.get()
    assert refund.payment_id == payment.pk
    assert (refund.amount, refund.currency) == (payment.amount, payment.currency)
    assert refund.provider_refund_id.startswith("mockrefund_")
    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED


def test_a_declined_payment_is_not_sent_back_because_nothing_arrived() -> None:
    """Only what actually went through can be given back (ADR 0006's separate state).

    An order that was declined once and paid on the retry has two rows, and refunding
    the declined one would be sending back money the gateway never took.
    """
    order, succeeded = a_cancelled_paid_order()
    declined = PaymentFactory.create(
        order=order, status=PaymentStatus.FAILED, provider_event_id="evt_declined"
    )

    refund_order(order.pk)

    assert [refund.payment_id for refund in Refund.objects.all()] == [succeeded.pk]
    assert not declined.refunds.exists()


def test_two_successful_payments_for_one_order_are_both_sent_back() -> None:
    # The second is the double payment PaymentAdmin already flags. The order is
    # cancelled, so the shop is entitled to neither sum.
    order, first = a_cancelled_paid_order()
    second = PaymentFactory.create(order=order, provider_event_id="evt_second")

    refund_order(order.pk)

    assert {refund.payment_id for refund in Refund.objects.all()} == {first.pk, second.pk}


def test_asking_for_the_same_refund_again_neither_records_nor_sends_a_second_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = CountingProvider()
    use_provider(monkeypatch, gateway)
    order, payment = a_cancelled_paid_order()

    refund_order(order.pk)
    refund_order(order.pk)

    assert Refund.objects.count() == 1
    # The gateway is asked once. Even if it were asked twice, both requests would carry
    # one key and one refund would happen -- but not asking at all is the cheaper answer
    # and is what the lookup buys.
    assert gateway.keys == [refund_idempotency_key(payment)]
    assert OutboxMessage.objects.filter(task_name=REFUND_CONFIRMATION_TASK).count() == 1


def test_a_second_cancellation_of_the_same_order_asks_for_no_second_refund() -> None:
    order, _ = a_cancelled_paid_order()

    assert cancel_order(order.pk) is False

    assert (
        OutboxMessage.objects.filter(
            task_name=REFUND_CANCELLED_ORDER_TASK, payload={"order_id": order.pk}
        ).count()
        == 1
    )


@pytest.mark.django_db(transaction=True)
def test_the_same_refund_message_delivered_twice_at_once_records_one_refund() -> None:
    """At-least-once delivery arriving as designed (ADR 0004), with two live workers.

    Both get past the lookup because neither has committed yet, both ask the gateway
    under the same derived key, and the unique constraint decides which row stands. The
    loser's confirmation email rolls back with its INSERT, so the customer is told once.
    """
    order, payment = a_cancelled_paid_order()
    both_ready = threading.Barrier(2)

    def deliver_the_message() -> None:
        try:
            both_ready.wait(timeout=30)
            refund_cancelled_order("message", order.pk)
        finally:
            connection.close()

    threads = [threading.Thread(target=deliver_the_message) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not any(thread.is_alive() for thread in threads), "a delivery never finished"
    assert Refund.objects.count() == 1
    assert Refund.objects.get().payment_id == payment.pk
    assert OutboxMessage.objects.filter(task_name=REFUND_CONFIRMATION_TASK).count() == 1


def test_the_key_the_gateway_is_asked_to_be_idempotent_on_is_the_same_every_time() -> None:
    # Derived and not drawn, unlike every other key in this project. What it has to be
    # is the same value again after a crash, so that a request whose answer was lost
    # asks for the refund that already exists rather than for a second one.
    payment = PaymentFactory.create()

    assert refund_idempotency_key(payment) == refund_idempotency_key(payment)
    assert len(refund_idempotency_key(payment)) <= 64
    assert refund_idempotency_key(payment) != refund_idempotency_key(
        PaymentFactory.create(provider_event_id="evt_other")
    )


def test_the_database_refuses_a_refund_larger_than_the_payment_it_belongs_to() -> None:
    """The cap is a rule about two rows, so it lives where the database can see both.

    A CHECK constraint sees only the row being written, so this one is a trigger. It is
    still an IntegrityError to every caller, and it is not a Python check that a future
    admin action, a data migration or a hand-typed UPDATE could route around.
    """
    payment = PaymentFactory.create(amount=Decimal("100.00"))

    with pytest.raises(IntegrityError, match="cannot exceed"):
        Refund.objects.create(
            payment=payment,
            amount=payment.amount + Decimal("0.01"),
            currency=payment.currency,
            provider_refund_id="mockrefund_toobig",
        )


def test_the_database_allows_a_refund_of_less_than_the_payment() -> None:
    # Nothing asks for one today -- a cancellation sends the whole payment back -- and
    # the cap is a ceiling rather than an equality, so partial refunds are a service
    # away and not a migration away. TODO(order-refunds): no caller creates one yet.
    payment = PaymentFactory.create(amount=Decimal("100.00"))

    refund = Refund.objects.create(
        payment=payment,
        amount=Decimal("40.00"),
        currency=payment.currency,
        provider_refund_id="mockrefund_partial",
    )

    assert refund.amount == Decimal("40.00")


def test_a_gateway_that_refuses_leaves_the_order_cancelled_and_the_money_flagged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The choice this task had to make, written as the outcome it produces.

    The cancellation is not rolled back, because by the time the gateway is asked it has
    committed: the stock is on the shelf, possibly already sold to somebody else, and the
    customer has been told the order is off. Undoing that to keep a refund and an order
    in step would trade a customer-visible fact for a bookkeeping one. What is left is
    money the shop is holding for a sale that is off, which is a discrepancy a person
    settles, and the flag is where they find it.
    """
    use_provider(monkeypatch, RefusingProvider())
    order, payment = a_cancelled_paid_order()

    refund_order(order.pk)

    order.refresh_from_db()
    payment.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    assert payment.needs_manual_review is True
    assert not Refund.objects.exists()
    # No refund happened, so no email says one did.
    assert not OutboxMessage.objects.filter(task_name=REFUND_CONFIRMATION_TASK).exists()


def test_a_refusal_for_one_payment_does_not_stop_the_next_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order, first = a_cancelled_paid_order()
    second = PaymentFactory.create(order=order, provider_event_id="evt_second")
    # One of the two is refused and the other is not. A refusal that propagated out of
    # the loop would leave the second sum with the shop and nothing saying so.
    use_provider(monkeypatch, RefusingProvider(first.provider_payment_id))

    refund_order(order.pk)

    first.refresh_from_db()
    second.refresh_from_db()
    assert first.needs_manual_review is True
    assert second.needs_manual_review is False
    assert [refund.payment_id for refund in Refund.objects.all()] == [second.pk]


def test_the_refund_message_queues_a_confirmation_the_consumer_sends_once() -> None:
    order, _ = a_cancelled_paid_order()

    refund_order(order.pk)

    message = OutboxMessage.objects.get(task_name=REFUND_CONFIRMATION_TASK)
    refund = Refund.objects.get()
    assert message.payload == {"refund_id": refund.pk}
    assert message.published_at is None

    send_refund_confirmation(str(message.id), refund.pk)
    send_refund_confirmation(str(message.id), refund.pk)

    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [order.contact_email]
    assert order.number in mail.outbox[0].subject
    refund.refresh_from_db()
    assert refund.confirmation_email_sent_at is not None


def test_the_refund_email_is_written_in_the_language_of_the_order() -> None:
    order, _ = a_cancelled_paid_order()
    Order.objects.filter(pk=order.pk).update(language="ru")
    refund_order(order.pk)

    # The worker has "en" active, the way it would after startup with no request ever
    # having run in this process; the email still comes out in the customer's language.
    with translation.override("en"):
        send_refund_confirmation("message", Refund.objects.get().pk)

    assert "Возврат" in mail.outbox[0].subject


def test_refunding_a_payment_directly_gives_back_the_refund_already_made() -> None:
    # The service every caller reaches, asserted on its own: a repeat is an answer, not
    # a second refund and not a refusal.
    _, payment = a_cancelled_paid_order()

    first = refund_payment(payment)
    again = refund_payment(payment)

    assert again.pk == first.pk
    assert Refund.objects.count() == 1


def test_a_refund_that_committed_while_the_gateway_was_answering_is_the_one_that_stands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The race the lookup cannot catch, made deterministic.

    The gateway is called outside the transaction, so another worker can commit its own
    refund for this payment in the time the call takes. Here the driver commits it, which
    is the same thing from this caller's point of view: the INSERT below loses to the
    unique constraint, and the answer is the row that won rather than a second refund.
    """
    _, payment = a_cancelled_paid_order()

    class GatewayThatIsBeatenToIt(MockPaymentProvider):
        def refund(self, *, provider_payment_id: str, amount: Money, idempotency_key: str) -> str:
            Refund.objects.create(
                payment=payment,
                amount=payment.amount,
                currency=payment.currency,
                provider_refund_id="mockrefund_from_the_other_worker",
            )
            return super().refund(
                provider_payment_id=provider_payment_id,
                amount=amount,
                idempotency_key=idempotency_key,
            )

    use_provider(monkeypatch, GatewayThatIsBeatenToIt())

    refund = refund_payment(payment)

    assert refund.provider_refund_id == "mockrefund_from_the_other_worker"
    assert Refund.objects.count() == 1
    # The loser's transaction unwound, and its confirmation email went with it.
    assert not OutboxMessage.objects.filter(task_name=REFUND_CONFIRMATION_TASK).exists()


def test_a_refusal_that_is_not_about_a_duplicate_is_not_dressed_up_as_one() -> None:
    """Recognising the constraint by name, and what happens when it is not that one.

    A payment of nothing is a payment the gateway reported as zero, and a refund of
    nothing is refused by a different constraint. Catching IntegrityError by type would
    swallow that and answer with a refund that was never written.
    """
    order = an_order(status=OrderStatus.PAID)
    payment = PaymentFactory.create(order=order, amount=Decimal("0.00"))

    with pytest.raises(IntegrityError, match="refund_amount_positive"):
        refund_payment(payment)

    assert not Refund.objects.exists()
