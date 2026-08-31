"""The payment port the shop depends on: what a gateway is asked, never how it answers.

ADR 0006 accepts one implementation behind this interface today because a second is
already on the roadmap -- Monobank, LiqPay or WayForPay, none of them chosen yet -- and
because the two halves of this interface are where the money actually is. Asking to be
paid is one call, and being told the answer is the other; between them sits the public
internet, which is why `parse_notification()` takes the request's raw bytes rather than
anything already interpreted. A signature covers the bytes the caller sent, so a body
that has been decoded and re-encoded on the way here is a body whose signature has
stopped meaning anything, and an interface that accepted a parsed payload would have
thrown that away before the driver ever saw it.

Verifying a notification belongs to the driver and nowhere else: the secret, the header
names, the algorithm and what exactly goes into the signed string are the provider's
choices, and a second driver will make different ones. What the shop keeps for itself is
everything after that -- which order was paid, whether the sum agrees, and what that
means for the order -- because none of it is a gateway's business.
"""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass

from core.exceptions import DomainError
from core.money import Money


@dataclass(frozen=True, slots=True)
class PaymentIntent:
    """The gateway's answer to "this order, this much, send the customer where?".

    `provider_payment_id` is the gateway's own name for the attempt, and it is the
    thread between this call and the notification that later reports its outcome.
    """

    provider_payment_id: str
    redirect_url: str


@dataclass(frozen=True, slots=True)
class PaymentNotification:
    """One webhook, verified and stated in the shop's own terms.

    `event_id` identifies the notification rather than the payment behind it: delivery
    is at-least-once by ADR 0004 and every gateway repeats a notification it has not
    seen acknowledged, so this is the value the shop deduplicates on.

    `is_successful` rather than a status enum, because the shop has exactly two answers
    to give today: the money arrived, or it did not. Refunds did not turn this into an
    enum after all -- the shop asks for one and is answered on the spot by refund()
    below, so a refund is never something a gateway has to tell it about out of the
    blue. A chargeback is, and it is the event that will add the third value here, once
    there is a real provider whose event list says what it is called.
    """

    event_id: str
    provider_payment_id: str
    order_number: str
    amount: Money
    is_successful: bool


class PaymentError(DomainError):
    """The payment port refused something."""


class RefundRejected(PaymentError):
    """The gateway would not send the money back, and repeating the call will not help.

    A refund is asked for once the shop has already decided the sale is off, so this is
    never a reason to leave the order half-cancelled. It is money the shop is still
    holding for something it did not sell, which is the discrepancy Payment already has
    a flag for, and a person with a policy is the only thing that resolves it.
    """


class NotificationRejected(PaymentError):
    """A webhook this shop will not act on, whatever it claims to say.

    The endpoint is public and unauthenticated, so every subclass here is an ordinary
    answer to hostile input rather than a failure of the shop: none of them carries a
    detail the caller does not already know, and the view answers all of them alike.
    """


class InvalidSignature(NotificationRejected):
    """The signature does not match the bytes that arrived, or there was none."""


class NotificationExpired(NotificationRejected):
    """Correctly signed, and too old to be acted on.

    Without an age limit a single notification captured once could be replayed for as
    long as the signing secret lived.
    """


class MalformedNotification(NotificationRejected):
    """Correctly signed and fresh, and not something this driver knows how to read."""


class PaymentProvider(ABC):
    """What the shop can ask a payment gateway, real or mocked, without knowing which."""

    @abstractmethod
    def create_intent(
        self, *, order_number: str, amount: Money, idempotency_key: str, return_url: str
    ) -> PaymentIntent:
        """Ask to be paid `amount` for `order_number` and say where the customer goes.

        `idempotency_key` is the gateway's, not the shop's: a create call repeated under
        one key must give back the attempt it already created rather than open a second
        one the customer could also pay.
        """

    @abstractmethod
    def parse_notification(self, *, body: bytes, headers: Mapping[str, str]) -> PaymentNotification:
        """Verify an incoming webhook and state what it says, or refuse it.

        `body` is the request exactly as it arrived. Signing covers those bytes, so a
        driver that re-serialised them would be checking a signature against something
        the sender never signed.

        Raises InvalidSignature, NotificationExpired and MalformedNotification.
        """

    @abstractmethod
    def refund(self, *, provider_payment_id: str, amount: Money, idempotency_key: str) -> str:
        """Send `amount` back for the payment the gateway calls `provider_payment_id`.

        Returns the gateway's own name for the refund, which is the only thread from the
        shop's record of it back to the money.

        `idempotency_key` is the gateway's, as it is on create_intent, and here it is
        what stands between a lost response and a customer refunded twice: the shop
        derives it from the payment rather than drawing it, so a call repeated after a
        crash asks for the same refund instead of a second one.

        Raises RefundRejected.
        """
