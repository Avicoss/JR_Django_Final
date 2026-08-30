"""The admin is where a payment that does not match its order has to be impossible to miss."""

from decimal import Decimal

import pytest
from django.test import Client

from orders.models import OrderStatus
from orders.tests.factories import OrderFactory
from payments.models import Payment, PaymentStatus, Refund
from payments.tests.factories import PaymentFactory
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PAYMENT_LIST_URL = "/admin/payments/payment/"
REFUND_LIST_URL = "/admin/payments/refund/"


def an_administrator() -> Client:
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(staff)
    return client


def a_payment(*, needs_manual_review: bool, order_status: str = OrderStatus.PAID) -> Payment:
    return PaymentFactory.create(
        order=OrderFactory.create(status=order_status),
        needs_manual_review=needs_manual_review,
    )


def test_a_payment_needing_a_human_sorts_above_the_ones_that_do_not() -> None:
    a_payment(needs_manual_review=False)
    flagged = a_payment(needs_manual_review=True, order_status=OrderStatus.CANCELLED)

    listing = an_administrator().get(PAYMENT_LIST_URL)

    assert listing.status_code == 200
    assert listing.context["cl"].result_list[0].pk == flagged.pk


def test_the_change_list_prints_the_order_status_next_to_the_payment() -> None:
    a_payment(needs_manual_review=True, order_status=OrderStatus.CANCELLED)

    # The admin is not language-prefixed, so the language it renders in is the one asked
    # for here. Without that this would assert against whatever LANGUAGE_CODE says today.
    page = an_administrator().get(PAYMENT_LIST_URL, headers={"accept-language": "en"})

    # The discrepancy in one line: money that succeeded against an order that is not
    # going to be shipped. Reading it should not need a second look in another table.
    assert "Cancelled" in page.content.decode()


def test_the_flag_can_be_filtered_on_by_itself() -> None:
    a_payment(needs_manual_review=False)
    flagged = a_payment(needs_manual_review=True, order_status=OrderStatus.CANCELLED)

    filtered = an_administrator().get(PAYMENT_LIST_URL, {"needs_manual_review__exact": "1"})

    assert [row.pk for row in filtered.context["cl"].result_list] == [flagged.pk]


def test_a_payment_cannot_be_typed_in_or_deleted_by_hand() -> None:
    # A payment is the shop's record of what a gateway said. One entered here would be a
    # record of money nobody received, and one deleted would be money nobody can find.
    payment = a_payment(needs_manual_review=True)
    admin_client = an_administrator()

    assert admin_client.get(f"{PAYMENT_LIST_URL}add/").status_code == 403
    assert admin_client.post(f"{PAYMENT_LIST_URL}{payment.pk}/delete/").status_code == 403


def test_the_flag_is_the_one_thing_a_human_may_change() -> None:
    payment = a_payment(needs_manual_review=True, order_status=OrderStatus.CANCELLED)

    response = an_administrator().post(
        f"{PAYMENT_LIST_URL}{payment.pk}/change/", {"needs_manual_review": ""}, follow=True
    )

    assert response.status_code == 200
    payment.refresh_from_db()
    assert not payment.needs_manual_review
    # Everything else stayed where it was: the form has no field to change it with.
    assert payment.amount == Decimal(payment.order.total_price)
    assert payment.status == PaymentStatus.SUCCEEDED


def test_a_refund_is_listed_under_the_order_it_belongs_to() -> None:
    payment = a_payment(needs_manual_review=False, order_status=OrderStatus.CANCELLED)
    refund = Refund.objects.create(
        payment=payment,
        amount=payment.amount,
        currency=payment.currency,
        provider_refund_id="mockrefund_listed",
    )

    page = an_administrator().get(REFUND_LIST_URL, headers={"accept-language": "en"})

    assert page.status_code == 200
    assert payment.order.number in page.content.decode()
    assert str(refund) == f"mockrefund_listed {refund.amount} {refund.currency}"


def test_a_refund_cannot_be_typed_in_or_deleted_by_hand() -> None:
    # A refund is written by the consumer that received the gateway's answer. One typed
    # in here would be a record of money nobody sent back.
    payment = a_payment(needs_manual_review=False)
    refund = Refund.objects.create(
        payment=payment,
        amount=payment.amount,
        currency=payment.currency,
        provider_refund_id="mockrefund_fixed",
    )
    client = an_administrator()

    assert client.get(f"{REFUND_LIST_URL}add/").status_code == 403
    assert client.post(f"{REFUND_LIST_URL}{refund.pk}/delete/").status_code == 403
