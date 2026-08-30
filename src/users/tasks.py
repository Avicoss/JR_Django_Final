import structlog
from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone, translation

from users.models import PasswordResetRequest

logger = structlog.get_logger(__name__)


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name="users.send_password_reset_email")  # type: ignore[untyped-decorator]
def send_password_reset_email(
    message_id: str, request_id: int, email: str, reset_url: str, language: str
) -> None:
    """Email a reset link, once, however many times this message is delivered.

    PasswordResetRequest.email_sent_at is checked before sending and written after, the
    same shape the order and payment confirmations use: a send that raises must leave
    the flag unset, because a lost reset email is a locked-out customer, not a rare
    inconvenience.

    email, reset_url and language all travel in the outbox payload rather than being
    looked up again here: they were fixed the moment the customer asked, by
    users.services.request_password_reset, and a lookup run later -- in a worker with
    no request and no session -- has no active language of its own to disagree with them.
    """
    reset_request = PasswordResetRequest.objects.get(pk=request_id)
    if reset_request.email_sent_at is not None:
        logger.info(
            "users.password_reset_already_sent", message_id=message_id, request_id=request_id
        )
        return
    context = {"reset_url": reset_url}
    with translation.override(language):
        subject = "".join(
            render_to_string("users/emails/password_reset_subject.txt", context).splitlines()
        )
        text_body = render_to_string("users/emails/password_reset.txt", context)
        html_body = render_to_string("users/emails/password_reset.html", context)
    message = EmailMultiAlternatives(subject, text_body, settings.DEFAULT_FROM_EMAIL, [email])
    message.attach_alternative(html_body, "text/html")
    message.send()
    PasswordResetRequest.objects.filter(pk=request_id, email_sent_at__isnull=True).update(
        email_sent_at=timezone.now()
    )
