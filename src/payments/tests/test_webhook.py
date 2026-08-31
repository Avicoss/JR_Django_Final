"""The webhook: the one door into this shop that anybody on the internet can knock on.

Three kinds of test. The same notification arriving twice leaves the shop exactly as one
arrival did, because at-least-once delivery is designed behaviour under ADR 0004 rather
than an incident. A request that fails one of the four checks standing in for
authentication changes nothing at all, and every one of those failures answers alike
down to the byte, because before the signature is checked the caller may be anybody. And
a properly signed notification the shop cannot attribute to anything it sold is
acknowledged rather than refused -- past the signature the caller is the gateway, and no
number of retries can conjure up the order -- but it is written down where a person
looks.
"""

import threading
from decimal import Decimal

import pytest
from django.db import IntegrityError, connection
from django.test import Client, override_settings
from django.utils import timezone

from core.money import Money
from inventory.models import StockItem
from inventory.services import reserve_stock
from inventory.tests.test_reservation import a_variant_holding
from orders.models import Order, OrderStatus
from orders.tests.factories import OrderFactory, OrderItemFactory
from payments import services
from payments.models import Payment, PaymentStatus, UnmatchedNotification, UnmatchedReason
from payments.providers import SIGNATURE_HEADER, MockPaymentProvider
from payments.services import record_payment_notification
from users.tests.factories import UserFactory

WEBHOOK_URL = "/payments/webhook/"

REJECTED = 400
ACCEPTED = 200

pytestmark = pytest.mark.django_db


def an_order(status: str = OrderStatus.PENDING, quantity: int = 2) -> Order:
    """An order whose one line is reserved in the ledger, as checkout leaves it."""
    order = OrderFactory.create(status=status)
    variant = a_variant_holding(10)
    OrderItemFactory.create(order=order, variant=variant, quantity=quantity)
    reserve_stock([(variant, quantity)], note=f"order {order.number}")
    return order


def notification_for(
    order: Order,
    *,
    event_id: str = "evt_1",
    amount: Money | None = None,
    is_successful: bool = True,
    sent_at: int | None = None,
) -> tuple[bytes, dict[str, str]]:
    return MockPaymentProvider().signed_notification(
        event_id=event_id,
        provider_payment_id="mockpay_1",
        order_number=order.number,
        amount=Money(order.total_price, order.currency) if amount is None else amount,
        is_successful=is_successful,
        sent_at=sent_at,
    )


def deliver(body: bytes, headers: dict[str, str], client: Client | None = None) -> int:
    response = (client or Client()).post(
        WEBHOOK_URL, data=body, content_type="application/json", headers=headers
    )
    return response.status_code


def shop_state(order: Order) -> tuple[str, int, tuple[int, int]]:
    """Everything a notification is able to move: the order, the payments, the shelf."""
    order.refresh_from_db()
    stock_item = StockItem.objects.get(variant=order.items.get().variant)
    return (
        order.status,
        Payment.objects.count(),
        (stock_item.quantity_on_hand, stock_item.quantity_reserved),
    )


def test_a_signed_notification_pays_the_order() -> None:
    order = an_order()

    assert deliver(*notification_for(order)) == ACCEPTED

    order.refresh_from_db()
    assert order.status == OrderStatus.PAID
    payment = Payment.objects.get()
    assert payment.order_id == order.pk
    assert payment.status == PaymentStatus.SUCCEEDED
    assert (payment.amount, payment.currency) == (order.total_price, order.currency)
    assert payment.provider_event_id == "evt_1"
    assert not payment.needs_manual_review


def test_the_same_notification_delivered_twice_pays_the_order_once() -> None:
    order = an_order()
    body, headers = notification_for(order)

    first = deliver(body, headers)
    second = deliver(body, headers)

    # Both acknowledged: a gateway that is told the second copy failed keeps sending it.
    assert (first, second) == (ACCEPTED, ACCEPTED)
    assert Payment.objects.count() == 1
    order.refresh_from_db()
    assert order.status == OrderStatus.PAID


def test_a_repeated_notification_gives_back_the_payment_the_first_one_wrote() -> None:
    order = an_order()
    body, headers = notification_for(order)
    notification = MockPaymentProvider().parse_notification(body=body, headers=headers)

    first = record_payment_notification(notification)
    again = record_payment_notification(notification)

    assert again.pk == first.pk
    assert Payment.objects.count() == 1


def test_a_refusal_from_any_other_constraint_is_not_mistaken_for_a_repeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The catch is by constraint name out of psycopg's diagnostics rather than by
    # exception type, so that "this notification is already recorded" cannot quietly
    # start meaning "something in this table refused a write".
    order = an_order()
    body, headers = notification_for(order)
    notification = MockPaymentProvider().parse_notification(body=body, headers=headers)
    record_payment_notification(notification)
    monkeypatch.setattr(services, "EVENT_CONSTRAINT", "a_constraint_by_another_name")

    with pytest.raises(IntegrityError):
        record_payment_notification(notification)


@pytest.mark.django_db(transaction=True)
def test_two_threads_delivering_one_notification_leave_one_payment_and_one_transition() -> None:
    order = an_order()
    body, headers = notification_for(order)
    both_ready = threading.Barrier(2)
    answers: list[int] = []

    def deliver_it() -> None:
        try:
            both_ready.wait(timeout=30)
            answers.append(deliver(body, headers))
        finally:
            connection.close()

    threads = [threading.Thread(target=deliver_it) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not any(thread.is_alive() for thread in threads), "a delivery never finished"
    # A second transition would have raised out of the state machine and answered 500,
    # and a second payment would be in the table. Neither is: the loser of the unique
    # index rolled its whole transaction back and acknowledged the copy it was sent.
    assert answers == [ACCEPTED, ACCEPTED]
    assert Payment.objects.count() == 1
    order.refresh_from_db()
    assert order.status == OrderStatus.PAID


def test_a_declined_payment_leaves_the_order_pending_with_its_stock_still_reserved() -> None:
    # The customer can try again until the timeout of task 3.2 takes the order back. If
    # the reservation were released here, the second attempt would find the shelf empty.
    order = an_order()

    assert deliver(*notification_for(order, is_successful=False)) == ACCEPTED

    assert shop_state(order) == (OrderStatus.PENDING, 1, (10, 2))
    payment = Payment.objects.get()
    assert payment.status == PaymentStatus.FAILED
    assert not payment.needs_manual_review


def test_a_declined_attempt_and_the_retry_after_it_are_two_rows_and_one_paid_order() -> None:
    order = an_order()

    deliver(*notification_for(order, event_id="evt_declined", is_successful=False))
    deliver(*notification_for(order, event_id="evt_paid"))

    assert [payment.status for payment in Payment.objects.order_by("id")] == [
        PaymentStatus.FAILED,
        PaymentStatus.SUCCEEDED,
    ]
    order.refresh_from_db()
    assert order.status == OrderStatus.PAID


def test_a_notification_with_no_signature_changes_nothing() -> None:
    order = an_order()
    before = shop_state(order)
    body, _ = notification_for(order)

    assert deliver(body, {}) == REJECTED

    assert shop_state(order) == before


def test_a_notification_signed_with_the_wrong_secret_changes_nothing() -> None:
    order = an_order()
    before = shop_state(order)
    with override_settings(PAYMENT_WEBHOOK_SECRET="somebody-elses-secret"):
        body, headers = notification_for(order)

    assert deliver(body, headers) == REJECTED

    assert shop_state(order) == before


def test_a_body_changed_after_it_was_signed_changes_nothing() -> None:
    # What checking the signature against request.body rather than against a re-encoded
    # payload is for. The headers are genuine; the bytes under them are not the bytes
    # they were made for.
    order = an_order()
    before = shop_state(order)
    _, headers = notification_for(order)
    tampered, _ = notification_for(order, amount=Money(Decimal("1.00"), order.currency))

    assert deliver(tampered, headers) == REJECTED

    assert shop_state(order) == before


@override_settings(PAYMENT_WEBHOOK_TOLERANCE_SECONDS=300)
def test_a_correctly_signed_notification_from_yesterday_changes_nothing() -> None:
    # Otherwise one captured request, correctly signed on the day, would stay good
    # forever: the signature over it never expires, only the window does.
    order = an_order()
    before = shop_state(order)
    a_day_ago = int(timezone.now().timestamp()) - 86_400

    assert deliver(*notification_for(order, sent_at=a_day_ago)) == REJECTED

    assert shop_state(order) == before


def test_an_amount_that_is_not_what_the_order_owes_settles_nothing() -> None:
    # Acknowledged, because a gateway answers a refusal by sending the message again and
    # a repeat cannot change what the order costs. Nothing is settled by it either: no
    # payment, and the order stays where it was.
    order = an_order()
    before = shop_state(order)
    short = Money(order.total_price - Decimal("1.00"), order.currency)

    assert deliver(*notification_for(order, amount=short)) == ACCEPTED

    assert shop_state(order) == before
    unmatched = UnmatchedNotification.objects.get()
    assert unmatched.reason == UnmatchedReason.AMOUNT_MISMATCH
    assert unmatched.order_number == order.number
    assert unmatched.amount == short.amount


def test_the_right_number_in_the_wrong_currency_is_not_the_amount_owed() -> None:
    order = an_order()
    before = shop_state(order)

    assert deliver(*notification_for(order, amount=Money(order.total_price, "USD"))) == ACCEPTED

    assert shop_state(order) == before
    assert UnmatchedNotification.objects.get().currency == "USD"


def test_a_notification_for_an_order_this_shop_never_had_is_acknowledged_and_recorded() -> None:
    """Somebody's money is with the gateway against a number nothing here matches.

    A 4xx would only buy an endless retry queue, and the retries could not fix it. It is
    either the wrong shop's credentials or a directory that has come apart, and both need
    a person, so the notification is written where a person is looking.
    """
    body, headers = MockPaymentProvider().signed_notification(
        event_id="evt_for_nobody",
        provider_payment_id="mockpay_2",
        order_number="ZZZZZ-99999",
        amount=Money(Decimal("6480.00"), "UAH"),
    )

    assert deliver(body, headers) == ACCEPTED

    assert Payment.objects.count() == 0
    assert Order.objects.count() == 0
    unmatched = UnmatchedNotification.objects.get()
    assert unmatched.reason == UnmatchedReason.UNKNOWN_ORDER
    assert unmatched.order_number == "ZZZZZ-99999"
    assert unmatched.amount == Decimal("6480.00")
    assert unmatched.is_successful


def test_an_unmatched_notification_delivered_twice_is_recorded_once() -> None:
    # At-least-once delivery does not stop applying because the shop could not act on
    # the message. Without the unique index this table would grow one row per retry, for
    # as long as the gateway kept trying.
    body, headers = MockPaymentProvider().signed_notification(
        event_id="evt_for_nobody",
        provider_payment_id="mockpay_2",
        order_number="ZZZZZ-99999",
        amount=Money(Decimal("6480.00"), "UAH"),
    )

    assert (deliver(body, headers), deliver(body, headers)) == (ACCEPTED, ACCEPTED)

    assert UnmatchedNotification.objects.count() == 1


def test_an_unmatched_notification_is_visible_in_the_admin() -> None:
    # The whole point of the row. A log line would say the same thing to nobody.
    deliver(
        *MockPaymentProvider().signed_notification(
            event_id="evt_for_nobody",
            provider_payment_id="mockpay_2",
            order_number="ZZZZZ-99999",
            amount=Money(Decimal("6480.00"), "UAH"),
        )
    )
    staff = UserFactory.create(is_staff=True, is_superuser=True)
    admin_client = Client()
    admin_client.force_login(staff)

    listing = admin_client.get("/admin/payments/unmatchednotification/")

    assert listing.status_code == 200
    assert [row.order_number for row in listing.context["cl"].result_list] == ["ZZZZZ-99999"]


def test_the_three_refusals_before_the_signature_is_trusted_answer_alike() -> None:
    # Byte-identical, and only these three. Until the signature has been checked the
    # caller may be anybody, so nothing about this shop may be inferable from the answer.
    order = an_order()
    body, headers = notification_for(order)
    client = Client()

    def answer(sent_body: bytes, sent_headers: dict[str, str]) -> tuple[int, bytes]:
        response = client.post(
            WEBHOOK_URL, data=sent_body, content_type="application/json", headers=sent_headers
        )
        return response.status_code, response.content

    unsigned = answer(body, {})
    wrongly_signed = answer(body, headers | {SIGNATURE_HEADER: "0" * 64})
    unreadable = answer(b"{}", MockPaymentProvider().signed_headers(b"{}"))

    assert unsigned == wrongly_signed == unreadable == (REJECTED, b'{"status": "rejected"}')


def test_money_arriving_for_a_cancelled_order_is_recorded_without_reviving_it() -> None:
    """The sequence task 3.2 makes possible: pay, time out, cancel, and then the money.

    The payment is real and is written down. The order is not moved: its goods went back
    on the shelf when it was cancelled and may already belong to somebody else. Nothing
    is refunded here -- giving money back is a decision with a policy behind it, and that
    policy is task 3.7 -- so the whole of the answer is that the row says so, loudly.
    """
    order = an_order(status=OrderStatus.CANCELLED)

    assert deliver(*notification_for(order)) == ACCEPTED

    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    payment = Payment.objects.get()
    assert payment.status == PaymentStatus.SUCCEEDED
    assert payment.amount == order.total_price
    assert payment.needs_manual_review


def test_a_second_payment_for_an_order_already_paid_is_flagged_rather_than_paid_twice() -> None:
    order = an_order()
    deliver(*notification_for(order, event_id="evt_paid"))

    assert deliver(*notification_for(order, event_id="evt_paid_again")) == ACCEPTED

    order.refresh_from_db()
    assert order.status == OrderStatus.PAID
    second = Payment.objects.get(provider_event_id="evt_paid_again")
    assert second.status == PaymentStatus.SUCCEEDED
    assert second.needs_manual_review
    assert not Payment.objects.get(provider_event_id="evt_paid").needs_manual_review


def test_a_declined_payment_for_a_cancelled_order_needs_nobody() -> None:
    # No money arrived, so there is no discrepancy to look at. Flagging it would fill the
    # admin's review list with rows that mean nothing.
    order = an_order(status=OrderStatus.CANCELLED)

    assert deliver(*notification_for(order, is_successful=False)) == ACCEPTED

    assert not Payment.objects.get().needs_manual_review


def test_the_webhook_needs_no_csrf_token_and_needs_the_signature_instead() -> None:
    # Exempting it is what makes the four checks above the only lock on this endpoint.
    order = an_order()
    strict = Client(enforce_csrf_checks=True)

    assert deliver(*notification_for(order), client=strict) == ACCEPTED


def test_the_webhook_answers_nothing_to_a_get() -> None:
    assert Client().get(WEBHOOK_URL).status_code == 405


def test_a_signed_body_the_driver_cannot_read_changes_nothing() -> None:
    order = an_order()
    before = shop_state(order)
    provider = MockPaymentProvider()
    body = b'{"event_id": "evt_1", "status": "chargeback"}'

    assert deliver(body, provider.signed_headers(body)) == REJECTED

    assert shop_state(order) == before


def test_a_rejection_says_nothing_but_that_it_was_rejected() -> None:
    order = an_order()
    body, headers = notification_for(order)

    response = Client().post(
        WEBHOOK_URL,
        data=body,
        content_type="application/json",
        headers=headers | {SIGNATURE_HEADER: "0" * 64},
    )

    assert response.status_code == REJECTED
    assert response.json() == {"status": "rejected"}


def test_a_refusal_from_any_other_constraint_is_not_mistaken_for_a_repeated_unmatched_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The same guarantee as above, for the other table: an unmatched notification is
    # recognised as already recorded by the name of the index that refused it, never by
    # the type of the error.
    for_nobody, its_headers = MockPaymentProvider().signed_notification(
        event_id="evt_for_nobody",
        provider_payment_id="mockpay_2",
        order_number="ZZZZZ-99999",
        amount=Money(Decimal("6480.00"), "UAH"),
    )
    notification = MockPaymentProvider().parse_notification(body=for_nobody, headers=its_headers)
    record_payment_notification(notification)
    monkeypatch.setattr(services, "UNMATCHED_EVENT_CONSTRAINT", "a_constraint_by_another_name")

    with pytest.raises(IntegrityError):
        record_payment_notification(notification)
