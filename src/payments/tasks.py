import structlog
from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone, translation

from payments.models import Payment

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
