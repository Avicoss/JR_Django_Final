"""The driver on its own: what it signs, what it refuses, and what it reads."""

import json
import time
from decimal import Decimal

import pytest
from django.test import override_settings

from core.money import Money
from payments.ports import InvalidSignature, MalformedNotification, NotificationExpired
from payments.providers import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    MockPaymentProvider,
    get_payment_provider,
)

A_HUNDRED_HRYVNIA = Money(Decimal("100.00"), "UAH")
AN_ORDER_NUMBER = "ABCDE-12345"
A_RETURN_URL = "https://shop.example/en/orders/ABCDE-12345/"

# The window every test that cares about the age of a notification states for itself,
# rather than leaning on whatever the deployed default happens to be.
within_a_known_window = override_settings(PAYMENT_WEBHOOK_TOLERANCE_SECONDS=300)


def a_notification(
    *,
    event_id: str = "evt_1",
    provider_payment_id: str = "mockpay_1",
    amount: Money = A_HUNDRED_HRYVNIA,
    is_successful: bool = True,
    sent_at: int | None = None,
) -> tuple[bytes, dict[str, str]]:
    """A signed notification with everything but the field under test left alone."""
    return MockPaymentProvider().signed_notification(
        event_id=event_id,
        provider_payment_id=provider_payment_id,
        order_number=AN_ORDER_NUMBER,
        amount=amount,
        is_successful=is_successful,
        sent_at=sent_at,
    )


def test_an_intent_asked_for_twice_under_one_key_is_one_payment() -> None:
    provider = MockPaymentProvider()

    def intent_under(idempotency_key: str) -> str:
        return provider.create_intent(
            order_number=AN_ORDER_NUMBER,
            amount=A_HUNDRED_HRYVNIA,
            idempotency_key=idempotency_key,
            return_url=A_RETURN_URL,
        ).provider_payment_id

    assert intent_under("the-same-key") == intent_under("the-same-key")
    assert intent_under("the-same-key") != intent_under("another-key")


def test_a_refund_asked_for_twice_under_one_key_is_one_refund() -> None:
    # The same guarantee as the intent above, and it is worth more here: a repeated
    # create can only cost the customer a second payment page, while a repeated refund
    # under two keys would take the money out of the shop's account twice.
    provider = MockPaymentProvider()

    def refund_under(idempotency_key: str) -> str:
        return provider.refund(
            provider_payment_id="mockpay_abc",
            amount=A_HUNDRED_HRYVNIA,
            idempotency_key=idempotency_key,
        )

    assert refund_under("the-same-key") == refund_under("the-same-key")
    assert refund_under("the-same-key") != refund_under("another-key")


def test_the_customer_is_sent_where_the_shop_asked_because_this_mock_hosts_no_page() -> None:
    # A real driver returns the gateway's own address here. That this one does not is the
    # single thing about the payment flow the mock cannot reproduce, and it is contained
    # to this line: nothing in services or views reads the address, it only follows it.
    intent = MockPaymentProvider().create_intent(
        order_number=AN_ORDER_NUMBER,
        amount=A_HUNDRED_HRYVNIA,
        idempotency_key="a-key",
        return_url=A_RETURN_URL,
    )

    assert intent.redirect_url == A_RETURN_URL


def test_a_notification_this_driver_signed_reads_back_as_it_was_written() -> None:
    body, headers = a_notification()

    notification = MockPaymentProvider().parse_notification(body=body, headers=headers)

    assert notification.event_id == "evt_1"
    assert notification.provider_payment_id == "mockpay_1"
    assert notification.order_number == AN_ORDER_NUMBER
    assert notification.amount == A_HUNDRED_HRYVNIA
    assert notification.is_successful


def test_a_declined_payment_reads_back_as_declined() -> None:
    body, headers = a_notification(is_successful=False)

    assert not MockPaymentProvider().parse_notification(body=body, headers=headers).is_successful


def test_the_same_notification_can_be_delivered_again_byte_for_byte() -> None:
    # Without this the idempotency of the webhook is untestable: at-least-once delivery
    # means the identical request arriving a second time, not a similar one.
    body, headers = a_notification()
    provider = MockPaymentProvider()

    assert provider.parse_notification(body=body, headers=headers) == (
        provider.parse_notification(body=body, headers=headers)
    )


def test_a_notification_with_no_signature_at_all_is_refused() -> None:
    body, _ = a_notification()

    with pytest.raises(InvalidSignature):
        MockPaymentProvider().parse_notification(body=body, headers={})


def test_a_signature_from_a_different_secret_is_refused() -> None:
    with override_settings(PAYMENT_WEBHOOK_SECRET="somebody-elses-secret"):
        body, headers = a_notification()

    with pytest.raises(InvalidSignature):
        MockPaymentProvider().parse_notification(body=body, headers=headers)


def test_a_signature_taken_from_another_body_does_not_travel_with_it() -> None:
    # Why the signature is checked against the raw bytes. A driver that verified a
    # re-serialised payload would accept this: the fields it went on to use would be the
    # tampered ones, and the signature would have been checked against a body neither
    # party ever sent.
    _, headers = a_notification()
    tampered, _ = a_notification(amount=Money(Decimal("1.00"), "UAH"))

    with pytest.raises(InvalidSignature):
        MockPaymentProvider().parse_notification(body=tampered, headers=headers)


def test_moving_the_timestamp_of_a_captured_request_breaks_its_signature() -> None:
    # The other half of the replay window: the timestamp is inside the signed string, so
    # a captured request cannot be made to look fresh without the secret.
    body, headers = a_notification(sent_at=int(time.time()) - 10_000)

    with pytest.raises(InvalidSignature):
        MockPaymentProvider().parse_notification(
            body=body, headers=headers | {TIMESTAMP_HEADER: str(int(time.time()))}
        )


def test_a_timestamp_that_is_not_a_number_of_seconds_is_treated_as_no_signature() -> None:
    body, headers = a_notification()

    with pytest.raises(InvalidSignature):
        MockPaymentProvider().parse_notification(
            body=body, headers=headers | {TIMESTAMP_HEADER: "yesterday"}
        )


@within_a_known_window
def test_a_correctly_signed_notification_from_yesterday_is_refused() -> None:
    body, headers = a_notification(sent_at=int(time.time()) - 86_400)

    with pytest.raises(NotificationExpired):
        MockPaymentProvider().parse_notification(body=body, headers=headers)


@within_a_known_window
def test_a_notification_from_inside_the_window_is_read() -> None:
    body, headers = a_notification(sent_at=int(time.time()) - 299)

    assert MockPaymentProvider().parse_notification(body=body, headers=headers).event_id == "evt_1"


def _payload(**overrides: str) -> bytes:
    return json.dumps(
        {
            "event_id": "evt_1",
            "payment_id": "mockpay_1",
            "order_number": AN_ORDER_NUMBER,
            "amount": "100.00",
            "currency": "UAH",
            "status": "succeeded",
        }
        | overrides
    ).encode()


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"not json at all", id="not json"),
        pytest.param(b'["a", "list"]', id="not an object"),
        pytest.param(b'{"status": "succeeded"}', id="fields missing"),
        pytest.param(_payload(amount="not a number"), id="amount is not a number"),
        pytest.param(_payload(currency="hryvnia"), id="currency is not a code"),
        pytest.param(_payload(status="refunded"), id="an outcome this driver cannot answer"),
    ],
)
def test_a_signed_body_the_driver_cannot_read_is_refused_rather_than_guessed_at(
    body: bytes,
) -> None:
    # Reached only with a valid signature: the parsing sits behind the signature check on
    # purpose, so this is what a misconfigured gateway meets, never a passing stranger.
    provider = MockPaymentProvider()

    with pytest.raises(MalformedNotification):
        provider.parse_notification(body=body, headers=provider.signed_headers(body))


def test_signed_headers_and_signed_notification_sign_the_same_way() -> None:
    body, headers = a_notification(sent_at=1_800_000_000)

    assert provider_signature(body) == headers[SIGNATURE_HEADER]


def provider_signature(body: bytes) -> str:
    return MockPaymentProvider().signed_headers(body, sent_at=1_800_000_000)[SIGNATURE_HEADER]


def test_the_active_driver_is_the_one_the_setting_names() -> None:
    assert isinstance(get_payment_provider(), MockPaymentProvider)
