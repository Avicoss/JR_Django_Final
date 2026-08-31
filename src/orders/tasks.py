from datetime import timedelta

import structlog
from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone, translation

from orders.models import Order
from orders.services import release_expired_reservations

logger = structlog.get_logger(__name__)


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name="orders.expire_pending_orders")  # type: ignore[untyped-decorator]
def expire_pending_orders() -> int:
    """Cancel checkouts left unpaid past the timeout and put their stock back on the shelf.

    A pending order holds a reservation, and a reservation is stock the shop is not
    allowed to sell to anybody else (ADR 0003). Somebody who closed the tab at the
    payment step would otherwise keep it off the shelf until an administrator noticed.
    """
    cutoff = timezone.now() - timedelta(minutes=settings.PENDING_ORDER_TIMEOUT_MINUTES)
    cancelled_count = release_expired_reservations(cutoff)
    logger.info(
        "orders.expired_pending_orders",
        cancelled=cancelled_count,
        cutoff=cutoff.isoformat(),
    )
    return cancelled_count


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name="orders.send_order_confirmation")  # type: ignore[untyped-decorator]
def send_order_confirmation(message_id: str, order_id: int) -> None:
    """Email the customer their order, once, however many times this message is delivered.

    order.confirmation_email_sent_at is checked before sending and written after, never
    the other way around: a send that raises has to leave the flag unset, or a transient
    SMTP failure would look exactly like a confirmation the customer actually received,
    which is the one outcome ADR 0004 exists to rule out. The price of that ordering is
    a duplicate email in the one case where two deliveries of this message are truly
    running at once rather than one after the other -- rare, and nowhere near as costly
    as a checkout that quietly never confirms.
    """
    order = _get_order(order_id)
    if order.confirmation_email_sent_at is not None:
        logger.info("orders.confirmation_already_sent", message_id=message_id, order_id=order_id)
        return
    _send_order_email(
        order,
        language=order.language,
        subject_template="orders/emails/order_confirmation_subject.txt",
        text_template="orders/emails/order_confirmation.txt",
        html_template="orders/emails/order_confirmation.html",
        to=[order.contact_email],
    )
    Order.objects.filter(pk=order_id, confirmation_email_sent_at__isnull=True).update(
        confirmation_email_sent_at=timezone.now()
    )


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name="orders.send_admin_order_notification")  # type: ignore[untyped-decorator]
def send_admin_order_notification(message_id: str, order_id: int) -> None:
    """Tell the shop a new order came in, once, however many times this message is delivered.

    Same idempotency shape as send_order_confirmation, kept in a column of its own: the
    two emails go to different people, over different connections, and one failing must
    not decide whether the other was ever attempted.

    Sent in the shop's own operating language rather than the customer's: an order
    placed in English is still an order a Ukrainian-speaking admin has to act on.
    """
    order = _get_order(order_id)
    if order.admin_notification_sent_at is not None:
        logger.info(
            "orders.admin_notification_already_sent", message_id=message_id, order_id=order_id
        )
        return
    _send_order_email(
        order,
        language=settings.LANGUAGE_CODE,
        subject_template="orders/emails/admin_order_notification_subject.txt",
        text_template="orders/emails/admin_order_notification.txt",
        html_template="orders/emails/admin_order_notification.html",
        to=[settings.SHOP_ADMIN_EMAIL],
    )
    Order.objects.filter(pk=order_id, admin_notification_sent_at__isnull=True).update(
        admin_notification_sent_at=timezone.now()
    )


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name="orders.send_order_cancellation")  # type: ignore[untyped-decorator]
def send_order_cancellation(message_id: str, order_id: int) -> None:
    """Tell the customer their order is off, once, however many times this is delivered.

    Queued by every cancellation there is -- the customer's own, the shop's, and the
    timeout that reclaims stock nobody paid for -- because from the customer's side those
    are one event: an order they placed is not going to arrive. An order that quietly
    stopped existing is the version of this that costs the shop a phone call.

    The email says nothing about a refund. Whether money goes back is a fact about a
    payment, this module knows nothing about payments, and by the time the gateway has
    actually sent it there is a second thing worth saying -- which payments.tasks says,
    in a message of its own.

    Same idempotency shape as the two above and for the same reason: checked before
    sending, written after.
    """
    order = _get_order(order_id)
    if order.cancellation_email_sent_at is not None:
        logger.info("orders.cancellation_already_sent", message_id=message_id, order_id=order_id)
        return
    _send_order_email(
        order,
        language=order.language,
        subject_template="orders/emails/order_cancellation_subject.txt",
        text_template="orders/emails/order_cancellation.txt",
        html_template="orders/emails/order_cancellation.html",
        to=[order.contact_email],
    )
    Order.objects.filter(pk=order_id, cancellation_email_sent_at__isnull=True).update(
        cancellation_email_sent_at=timezone.now()
    )


def _get_order(order_id: int) -> Order:
    # The lines are the one relation these templates cross; everything else they read
    # -- the address, the totals, the currency -- already lives on the row itself.
    return Order.objects.prefetch_related("items").get(pk=order_id)


def _send_order_email(
    order: Order,
    *,
    language: str,
    subject_template: str,
    text_template: str,
    html_template: str,
    to: list[str],
) -> None:
    context = {"order": order}
    # The language an order's own emails render in comes from the column above, never
    # from whatever this worker process happens to have active: nothing set it for this
    # thread, and a payment confirmation can run days after the request that placed the
    # order and its LocaleMiddleware are both long gone.
    with translation.override(language):
        subject = "".join(render_to_string(subject_template, context).splitlines())
        text_body = render_to_string(text_template, context)
        html_body = render_to_string(html_template, context)
    email = EmailMultiAlternatives(subject, text_body, settings.DEFAULT_FROM_EMAIL, to)
    email.attach_alternative(html_body, "text/html")
    email.send()
