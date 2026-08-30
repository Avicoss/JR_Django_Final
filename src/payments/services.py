"""Asking to be paid, and acting on what the gateway answers.

The dependency between this module and `orders` runs one way only: a payment points at
an order and moves it, an order knows nothing about payments. That is why the state
machine is called from here rather than the other way round, and why nothing in
`orders` imports this module.

Two things here are written to be repeated rather than to happen once. Pressing the
button twice must open one payment at the gateway, which is what a stored idempotency
key buys and what the partial unique index on open attempts enforces. And the same
notification arriving twice must move nothing twice: delivery is at-least-once by ADR
0004, which for a gateway means it repeats until it sees an acknowledgement and
sometimes after that, so a second copy is ordinary traffic and not an incident. The
whole of that second defence is one unique index on the gateway's own event identifier
-- the first INSERT wins, the second is refused by PostgreSQL, and the refusal is
answered with the payment that already exists rather than with a second payment, a
second transition and a second confirmation email queued behind it.
"""

import secrets

import psycopg
import structlog
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.exceptions import DomainError
from core.money import Money
from core.services import enqueue_message
from orders.models import Order, OrderStatus
from payments.models import (
    Payment,
    PaymentAttempt,
    PaymentStatus,
    UnmatchedNotification,
    UnmatchedReason,
)
from payments.ports import PaymentIntent, PaymentNotification
from payments.providers import get_payment_provider

logger = structlog.get_logger(__name__)

# The three constraints this module recognises by name out of the driver's diagnostics.
# Named rather than caught by exception type so that answering one refusal cannot
# quietly start answering another.
EVENT_CONSTRAINT = "payment_provider_event_id_unique"
UNMATCHED_EVENT_CONSTRAINT = "unmatched_provider_event_id_unique"
OPEN_ATTEMPT_CONSTRAINT = "one_open_payment_attempt_per_order"

# Registered by payments.tasks under this exact name; read from here rather than typed
# again there, so that renaming the task cannot leave the enqueue call naming the old one.
PAYMENT_CONFIRMATION_TASK = "payments.send_payment_confirmation"

# Thirty-two bytes from the system CSPRNG, urlsafe-encoded, the same as the checkout's
# own key. It travels to the gateway and authorises opening a payment against one order,
# so it has to be unguessable and not merely unique.
IDEMPOTENCY_KEY_BYTES = 32


class PaymentRefused(DomainError):
    """A properly signed notification the shop cannot attribute to something it sold.

    Raised inside the transaction that would otherwise have recorded the payment, and
    answered there: neither case is one a gateway can fix by sending the message again,
    so both end as an UnmatchedNotification a person can read rather than as a refusal a
    machine would retry forever.
    """


class UnknownOrder(PaymentRefused):
    """The notification names an order this shop has no record of."""


class AmountMismatch(PaymentRefused):
    """The sum paid is not the sum owed, so the shop does not call the order settled."""


def start_payment(order: Order, *, return_url: str) -> PaymentIntent:
    """Ask the gateway to be paid for `order` and say where to send the customer.

    Pressing the button again while an attempt is still open sends the gateway the key
    that attempt was drawn with, so it hands back the payment it already opened. Two
    open payments for one order is how a customer ends up charged twice, and the partial
    unique index on PaymentAttempt is what makes that impossible rather than unlikely.

    The gateway is called outside the transaction that claims the attempt. A driver
    talking to a real gateway does an HTTP round trip here, and holding a row lock for
    the length of one is the mistake ADR 0006 names for the shipping quote.
    """
    attempt = _open_attempt_for(order)
    return get_payment_provider().create_intent(
        order_number=order.number,
        amount=Money(order.total_price, order.currency),
        idempotency_key=attempt.idempotency_key,
        return_url=return_url,
    )


def record_payment_notification(
    notification: PaymentNotification,
) -> Payment | UnmatchedNotification:
    """Record what the gateway reported and move the order if the money arrived.

    Safe to call with the same notification any number of times: the second call gives
    back the row the first one wrote, having changed nothing.

    A notification naming an order this shop does not have, or an amount that is not the
    one owed, is recorded as an UnmatchedNotification instead and nothing is refused
    back to the caller. A gateway answers a refusal by sending the message again, and no
    number of repeats can conjure up the order or change what it costs.
    """
    try:
        with transaction.atomic():
            return _record_once(notification)
    except PaymentRefused as refusal:
        return _record_unmatched(notification, refusal)
    except IntegrityError as refusal:
        if _refused_by(refusal) != EVENT_CONSTRAINT:
            raise
        # At-least-once delivery arriving as designed. The row the winner wrote is the
        # answer; everything this call had done went down with the transaction unwinding
        # around this line, the order transition included.
        logger.info(
            "payments.notification_already_recorded",
            event_id=notification.event_id,
            order_number=notification.order_number,
        )
        # get() rather than first(): the constraint refuses a duplicate only of a row
        # that has committed, so the row is there. Its absence would be a defect worth
        # seeing rather than a case worth handling.
        return Payment.objects.get(provider_event_id=notification.event_id)


def _open_attempt_for(order: Order) -> PaymentAttempt:
    try:
        with transaction.atomic():
            open_already = PaymentAttempt.objects.filter(
                order=order, resolved_at__isnull=True
            ).first()
            if open_already is not None:
                return open_already
            return PaymentAttempt.objects.create(
                order=order, idempotency_key=secrets.token_urlsafe(IDEMPOTENCY_KEY_BYTES)
            )
    except IntegrityError as refusal:
        if _refused_by(refusal) != OPEN_ATTEMPT_CONSTRAINT:
            raise
        # Two clicks that both got past the lookup before either committed. The loser's
        # insert waits on the partial index, is refused the moment the winner commits,
        # and the key this customer goes to the gateway with is the winner's.
        return PaymentAttempt.objects.get(order=order, resolved_at__isnull=True)


def _record_once(notification: PaymentNotification) -> Payment:
    # Locked before it is read, and held until this transaction ends. The expiry task of
    # 3.2 may be about to cancel this very order, and the decision below -- pay it, or
    # record that the money came too late -- has to be made against a status that cannot
    # move underneath it. It is also the same lock order every other writer of an order
    # uses: the order row first, anything else after.
    order = Order.objects.select_for_update().filter(number=notification.order_number).first()
    if order is None:
        raise UnknownOrder(f"No order numbered {notification.order_number}.")
    if notification.amount != Money(order.total_price, order.currency):
        raise AmountMismatch(
            f"{notification.amount} paid against {order.total_price} {order.currency} owed."
        )
    # The gate. Everything after this line runs exactly once per notification, because a
    # second copy of it never gets past this INSERT.
    payment = Payment.objects.create(
        order=order,
        status=PaymentStatus.SUCCEEDED if notification.is_successful else PaymentStatus.FAILED,
        amount=notification.amount.amount,
        currency=notification.amount.currency,
        provider_payment_id=notification.provider_payment_id,
        provider_event_id=notification.event_id,
        # Money that arrived for an order in no state to take it. The order is left
        # exactly as it is: cancelled means its goods went back on the shelf and may
        # already belong to somebody else, and paid means this is a second payment.
        needs_manual_review=notification.is_successful and order.status != OrderStatus.PENDING,
    )
    # Whatever the gateway said, this attempt is over. A declined card therefore leaves
    # the order free to open a new one under a new key, which is what a retry needs: the
    # old key would only fetch back the payment the gateway has already refused.
    PaymentAttempt.objects.filter(order=order, resolved_at__isnull=True).update(
        resolved_at=timezone.now()
    )
    if not notification.is_successful:
        # A declined card changes nothing else about the order. It stays pending and
        # keeps its stock reserved, so the customer can try again until the timeout.
        return payment
    if payment.needs_manual_review:
        logger.warning(
            "payments.payment_needs_manual_review",
            payment_id=payment.pk,
            order_number=order.number,
            order_status=order.status,
            amount=str(notification.amount),
        )
        return payment
    order.mark_paid()
    order.save(update_fields=["status", "updated_at"])
    # Written in the same transaction as the payment and the order transition (ADR
    # 0004): if the notification turns out to be a duplicate the caller answers with
    # (the IntegrityError branch of record_payment_notification), everything here,
    # this message included, unwinds with it and no second confirmation is queued.
    enqueue_message(PAYMENT_CONFIRMATION_TASK, {"payment_id": payment.pk})
    return payment


def _record_unmatched(
    notification: PaymentNotification, refusal: PaymentRefused
) -> UnmatchedNotification:
    """Write down money the shop cannot account for, where somebody will see it.

    In a new transaction, the one that raised having rolled back. That rollback is the
    point: no payment, no transition, nothing touched on the order this notification
    named, and a row in a table of its own saying what arrived and why it fitted nothing.
    """
    reason = (
        UnmatchedReason.UNKNOWN_ORDER
        if isinstance(refusal, UnknownOrder)
        else UnmatchedReason.AMOUNT_MISMATCH
    )
    logger.warning(
        "payments.notification_unmatched",
        event_id=notification.event_id,
        order_number=notification.order_number,
        amount=str(notification.amount),
        successful=notification.is_successful,
        reason=reason.value,
    )
    try:
        with transaction.atomic():
            return UnmatchedNotification.objects.create(
                provider_event_id=notification.event_id,
                provider_payment_id=notification.provider_payment_id,
                order_number=notification.order_number,
                amount=notification.amount.amount,
                currency=notification.amount.currency,
                is_successful=notification.is_successful,
                reason=reason,
            )
    except IntegrityError as already_seen:
        if _refused_by(already_seen) != UNMATCHED_EVENT_CONSTRAINT:
            raise
        return UnmatchedNotification.objects.get(provider_event_id=notification.event_id)


def _refused_by(error: IntegrityError) -> str | None:
    """The constraint PostgreSQL named when it refused a write, if it named one.

    Read out of the driver's diagnostics rather than matched in the message text, so
    that catching a repeated notification cannot quietly start catching something else.
    The same three lines as orders.services._refused_by and inventory.services._refused_by,
    and deliberately not shared with them: the three would need somewhere neutral to
    live, and a utility module holding one function is the worse of the two trades.
    """
    cause = error.__cause__
    return cause.diag.constraint_name if isinstance(cause, psycopg.Error) else None
