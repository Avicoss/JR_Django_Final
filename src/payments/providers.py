"""The mock payment driver: a gateway that signs its notifications and charges nothing.

What it mocks is not the arithmetic -- there is none -- but the shape of the traffic. A
real gateway hands back a hosted page, then calls the shop over the public internet with
a signed notification, then calls again if it did not see the first one acknowledged.
The second and third of those are where money is lost, so this driver reproduces them
exactly: the same signature scheme, the same replay window, and `signed_notification()`
so that both outcomes and the repeat can be delivered on demand.

Refunding is the one call here that neither signs nor verifies anything: a real gateway
answers it over HTTP and may refuse, so `refund()` is written to be repeatable under one
key rather than to be safe to repeat by luck.

The one thing it does not reproduce is a hosted payment page. There is nothing to type a
card into, so `create_intent()` sends the customer straight back where they came from; a
real driver returns the gateway's own address there instead, and nothing else in this
module or in `services` changes when it does.
"""

import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from django.conf import settings
from django.utils.module_loading import import_string

from core.exceptions import InvariantViolation
from core.money import Money
from payments.ports import (
    InvalidSignature,
    MalformedNotification,
    NotificationExpired,
    PaymentIntent,
    PaymentNotification,
    PaymentProvider,
)

# Named the way a gateway names its own, and read case-insensitively out of
# django.http.HttpHeaders, which is what the webhook view hands the driver.
SIGNATURE_HEADER = "X-Payment-Signature"
TIMESTAMP_HEADER = "X-Payment-Timestamp"

SUCCEEDED = "succeeded"
FAILED = "failed"


class MockPaymentProvider(PaymentProvider):
    """A gateway that always agrees to be paid and reports the outcome by webhook."""

    def create_intent(
        self, *, order_number: str, amount: Money, idempotency_key: str, return_url: str
    ) -> PaymentIntent:
        # Derived from the key rather than drawn at random, because that is what an
        # idempotency key buys from a real gateway: asking twice under one key opens one
        # payment, not two the customer could both be charged for.
        digest = hashlib.sha256(idempotency_key.encode()).hexdigest()[:24]
        return PaymentIntent(provider_payment_id=f"mockpay_{digest}", redirect_url=return_url)

    def refund(self, *, provider_payment_id: str, amount: Money, idempotency_key: str) -> str:
        # Derived from the key for the reason create_intent derives the payment id from
        # it: asking twice under one key is one refund at the gateway, and the shop finds
        # that out by getting the same identifier back rather than by being charged for
        # its own lost response.
        digest = hashlib.sha256(idempotency_key.encode()).hexdigest()[:24]
        return f"mockrefund_{digest}"

    def parse_notification(self, *, body: bytes, headers: Mapping[str, str]) -> PaymentNotification:
        timestamp = headers.get(TIMESTAMP_HEADER, "")
        signature = headers.get(SIGNATURE_HEADER, "")
        # compare_digest and not ==, and on a value that may well be empty or the wrong
        # length: a string comparison returns as soon as two bytes differ, and the time
        # it took to return is a measurement of how much of the signature was guessed
        # correctly. Enough measurements of that build the rest of it.
        #
        # A timestamp that is not a whole number of seconds is refused here rather than
        # later, and as an unsigned request rather than as a malformed one, because that
        # is what it is: this driver never signs one, so nothing it signed can carry it.
        if not _is_seconds(timestamp) or not hmac.compare_digest(
            _signature(timestamp, body), signature
        ):
            raise InvalidSignature("The signature does not cover these bytes.")
        # Only now, on a timestamp the signature has vouched for. Checking the age of a
        # number the sender could have chosen freely would be checking nothing: what
        # makes the window mean something is that an attacker replaying a captured
        # request cannot move it without invalidating the signature over it.
        if abs(time.time() - int(timestamp)) > settings.PAYMENT_WEBHOOK_TOLERANCE_SECONDS:
            raise NotificationExpired(f"Signed at {timestamp}, outside the replay window.")
        return _read_payload(body)

    def signed_notification(
        self,
        *,
        event_id: str,
        provider_payment_id: str,
        order_number: str,
        amount: Money,
        is_successful: bool = True,
        sent_at: int | None = None,
    ) -> tuple[bytes, dict[str, str]]:
        """The body and headers this driver accepts, for the tests and the demo flow.

        A mock gateway that cannot deliver a notification is not a mock of a gateway.
        The signature, the replay window and the repeated delivery are the parts of this
        port that stand between the shop and its money, and nothing else in the project
        can produce a request that exercises them.
        """
        body = json.dumps(
            {
                "event_id": event_id,
                "payment_id": provider_payment_id,
                "order_number": order_number,
                "amount": str(amount.amount),
                "currency": amount.currency,
                "status": SUCCEEDED if is_successful else FAILED,
            }
        ).encode()
        return body, self.signed_headers(body, sent_at=sent_at)

    def signed_headers(self, body: bytes, *, sent_at: int | None = None) -> dict[str, str]:
        """What this driver would send alongside `body`, whatever `body` happens to be.

        Split out of signed_notification so that a caller can sign bytes this driver
        would refuse to read: a signed body is the only way to reach the parsing behind
        the signature check, and a test of that parsing has nowhere else to start.
        """
        timestamp = str(int(time.time()) if sent_at is None else sent_at)
        return {TIMESTAMP_HEADER: timestamp, SIGNATURE_HEADER: _signature(timestamp, body)}


def get_payment_provider() -> PaymentProvider:
    """The active payment driver, read from settings so a new one is a config change.

    The same shape as STORAGES, EMAIL_BACKEND and SHIPPING_PROVIDER elsewhere in this
    project: putting a real gateway behind the webhook is a settings change and an
    import path, not a change to any caller of this function.
    """
    provider_class: type[PaymentProvider] = import_string(settings.PAYMENT_PROVIDER)
    return provider_class()


def _signature(timestamp: str, body: bytes) -> str:
    """HMAC over the timestamp and the raw body together, so neither can be swapped.

    Signing the body alone would leave a captured request replayable forever; signing
    the timestamp alone would let any body be sent with a fresh one.
    """
    signed = timestamp.encode() + b"." + body
    return hmac.new(settings.PAYMENT_WEBHOOK_SECRET.encode(), signed, hashlib.sha256).hexdigest()


def _is_seconds(timestamp: str) -> bool:
    # Twenty digits is past the end of any clock and well short of the length at which
    # int() itself starts refusing strings, which a public header field is no place to
    # discover. isascii() narrows isdigit() to 0-9: int() reads some of the rest and
    # raises on others.
    return len(timestamp) <= 20 and timestamp.isascii() and timestamp.isdigit()


def _read_payload(body: bytes) -> PaymentNotification:
    try:
        payload: dict[str, Any] = json.loads(body)
        status = payload["status"]
        if status not in (SUCCEEDED, FAILED):
            raise MalformedNotification(f"{status!r} is not an outcome this driver reads.")
        return PaymentNotification(
            event_id=str(payload["event_id"]),
            provider_payment_id=str(payload["payment_id"]),
            order_number=str(payload["order_number"]),
            amount=Money(Decimal(str(payload["amount"])), str(payload["currency"])),
            is_successful=status == SUCCEEDED,
        )
    # Everything a hand-written body can be wrong about: not JSON, not an object, a
    # field missing, an amount that is not a number, a currency that is not a code.
    # InvariantViolation is Money refusing the last of those.
    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
        KeyError,
        TypeError,
        InvalidOperation,
        InvariantViolation,
    ) as broken:
        raise MalformedNotification(f"{type(broken).__name__}: {broken}") from broken
