import structlog
from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone, translation

from orders.services import REFUND_CANCELLED_ORDER_TASK
from payments.models import Payment, Refund
from payments.services import refund_order

logger = structlog.get_logger(__name__)


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name="payments.send_payment_confirmation")  # type: ignore[untyped-decorator]
def send_payment_confirmation(message_id: str, payment_id: int) -> None:
    """Email the customer that their payment went through, once, however often this is delivered.

    payment.confirmation_email_sent_at is checked before sending and written after, the
    same shape orders.tasks.send_order_confirmation uses and for the same reason: a send
    that raises must leave the flag unset rather than mark an email sent that never
    left, because the one failure this project never trades away is a payment the
    customer made and was never told about.
    """
    payment = Payment.objects.select_related("order").get(pk=payment_id)
    if payment.confirmation_email_sent_at is not None:
        logger.info(
            "payments.confirmation_already_sent", message_id=message_id, payment_id=payment_id
        )
        return
    order = payment.order
    context = {"order": order, "payment": payment}
    # order.language, not whatever this worker happens to have active: the webhook that
    # triggered this task carries no session and no Accept-Language, and the order is
    # the only place the customer's language survived from checkout to now.
    with translation.override(order.language):
        subject = "".join(
            render_to_string(
                "payments/emails/payment_confirmation_subject.txt", context
            ).splitlines()
        )
        text_body = render_to_string("payments/emails/payment_confirmation.txt", context)
        html_body = render_to_string("payments/emails/payment_confirmation.html", context)
    email = EmailMultiAlternatives(
        subject, text_body, settings.DEFAULT_FROM_EMAIL, [order.contact_email]
    )
    email.attach_alternative(html_body, "text/html")
    email.send()
    Payment.objects.filter(pk=payment_id, confirmation_email_sent_at__isnull=True).update(
        confirmation_email_sent_at=timezone.now()
    )


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name=REFUND_CANCELLED_ORDER_TASK)  # type: ignore[untyped-decorator]
def refund_cancelled_order(message_id: str, order_id: int) -> None:
    """Send back the money for an order the shop has cancelled, once per payment.

    The name comes from orders.services, which enqueues the message without importing
    anything here: an order that was paid for and is now cancelled owes its customer
    their money, and that sentence is the whole of what `orders` has to know (ADR 0006).

    Repeating this is what the design expects rather than what it survives. Delivery is
    at-least-once (ADR 0004), and the unique constraint on the refund plus a gateway key
    derived from the payment mean a second delivery asks for the same refund and records
    nothing new.
    """
    refund_order(order_id)


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name="payments.send_refund_confirmation")  # type: ignore[untyped-decorator]
def send_refund_confirmation(message_id: str, refund_id: int) -> None:
    """Tell the customer the money is on its way back, once, however often this is delivered.

    Sent when the gateway has agreed to the refund rather than when the shop decided to
    ask for one, which is why it is a second email and not a sentence inside the
    cancellation notice: a refund the gateway refuses is a real outcome, and a customer
    promised money that never arrives writes to support about it.

    Same idempotency shape as send_payment_confirmation: the flag is checked before
    sending and written after, because a payment the customer made and was never told
    about is the failure this project trades nothing away for.
    """
    refund = Refund.objects.select_related("payment__order").get(pk=refund_id)
    if refund.confirmation_email_sent_at is not None:
        logger.info(
            "payments.refund_confirmation_already_sent", message_id=message_id, refund_id=refund_id
        )
        return
    order = refund.payment.order
    context = {"order": order, "refund": refund}
    # order.language, the same as every other email about this order: a Celery worker
    # serves no request and has no active language of its own, and the order is where
    # the customer's survived from checkout.
    with translation.override(order.language):
        subject = "".join(
            render_to_string(
                "payments/emails/refund_confirmation_subject.txt", context
            ).splitlines()
        )
        text_body = render_to_string("payments/emails/refund_confirmation.txt", context)
        html_body = render_to_string("payments/emails/refund_confirmation.html", context)
    email = EmailMultiAlternatives(
        subject, text_body, settings.DEFAULT_FROM_EMAIL, [order.contact_email]
    )
    email.attach_alternative(html_body, "text/html")
    email.send()
    Refund.objects.filter(pk=refund_id, confirmation_email_sent_at__isnull=True).update(
        confirmation_email_sent_at=timezone.now()
    )
