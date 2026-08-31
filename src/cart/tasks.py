from datetime import timedelta

import structlog
from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone, translation

from cart.models import Cart
from cart.selectors import get_cart_contents
from cart.services import delete_abandoned_anonymous_carts, enqueue_abandoned_cart_emails
from users.services import build_abandoned_cart_opt_out_url

logger = structlog.get_logger(__name__)


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name="cart.purge_abandoned_carts")  # type: ignore[untyped-decorator]
def purge_abandoned_carts() -> int:
    """Delete anonymous carts nobody has touched for the retention window (ADR 0002).

    Anonymous carts accumulate with no account to attach them to and nothing to expire
    them, so they are the one thing in this schema that grows without bound. Carts
    belonging to an account are never swept: those are what abandoned-cart recovery
    reads, and an account is how the shop reaches their owner.
    """
    cutoff = timezone.now() - timedelta(days=settings.ANONYMOUS_CART_RETENTION_DAYS)
    deleted_count = delete_abandoned_anonymous_carts(cutoff)
    logger.info("cart.purged_abandoned", deleted=deleted_count, cutoff=cutoff.isoformat())
    return deleted_count


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name="cart.send_abandoned_cart_emails")  # type: ignore[untyped-decorator]
def send_abandoned_cart_emails() -> int:
    """Queue one abandoned-cart message for every account cart stale past the window.

    Only the producer half of task 9.3: this writes outbox rows through
    cart.services.enqueue_abandoned_cart_emails and returns how many, the same shape
    orders.tasks.expire_pending_orders takes around orders.services.release_expired_
    reservations. The actual send, and the idempotency that protects a customer from
    reading this twice, belongs to send_abandoned_cart_email below.
    """
    cutoff = timezone.now() - timedelta(hours=settings.ABANDONED_CART_EMAIL_WINDOW_HOURS)
    queued_count = enqueue_abandoned_cart_emails(cutoff)
    logger.info("cart.abandoned_cart_emails_queued", queued=queued_count, cutoff=cutoff.isoformat())
    return queued_count


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(name="cart.send_abandoned_cart_email")  # type: ignore[untyped-decorator]
def send_abandoned_cart_email(message_id: str, cart_id: int) -> None:
    """Email one customer what is still in their cart, once, however many times delivered.

    Cart.abandoned_email_sent_at is checked before sending and written after, never the
    other way around, for the same reason orders.tasks.send_order_confirmation keeps its
    own marker in that order (ADR 0004): a send that raises has to leave the flag unset,
    or a transient SMTP failure would look exactly like a message the customer actually
    received.

    Two things are re-read here rather than trusted from whatever was true when this
    cart was selected as a candidate, because a message can sit in the outbox for a
    while before a worker picks it up:

    - the cart's current lines. A customer who checked out in the meantime has an empty
      cart, and this cart.selectors.list_cart_items empty. This is task 9.3's own
      finding: a cart with no lines is never written to, and the marker is left unset,
      because nothing was actually sent -- a cart that fills up again later is a new
      abandonment and still gets the one message task 9.3 allows.
    - the customer's opt-out flag, in case they followed the link on an earlier message
      about a different, now-irrelevant cart between being selected and this running.

    cart.language carries the language this is written in, the way order.language does
    for a confirmation (ADR 0004): the worker has no request and no active locale of its
    own, and by the time this runs the customer may not even be on the site.
    """
    cart = Cart.objects.select_related("customer").filter(pk=cart_id).first()
    if cart is None:
        logger.info(
            "cart.abandoned_cart_email_no_such_cart", message_id=message_id, cart_id=cart_id
        )
        return
    customer = cart.customer
    if customer is None:
        # An account cart's customer is never cleared once set; kept as a guard because
        # the column is nullable at the database, and a consumer reading a row a
        # different, later change might produce must not crash on it.
        logger.warning(
            "cart.abandoned_cart_email_no_customer", message_id=message_id, cart_id=cart_id
        )
        return
    if cart.abandoned_email_sent_at is not None:
        logger.info(
            "cart.abandoned_cart_email_already_sent", message_id=message_id, cart_id=cart_id
        )
        return
    if customer.abandoned_cart_opt_out_at is not None:
        logger.info("cart.abandoned_cart_email_opted_out", message_id=message_id, cart_id=cart_id)
        return
    contents = get_cart_contents(cart)
    if not contents.lines:
        logger.info("cart.abandoned_cart_email_now_empty", message_id=message_id, cart_id=cart_id)
        return
    with translation.override(cart.language):
        context = {
            "lines": contents.lines,
            "total": contents.total,
            "cart_url": f"{settings.SHOP_BASE_URL.rstrip('/')}{reverse('cart:detail')}",
            "opt_out_url": build_abandoned_cart_opt_out_url(customer),
        }
        subject = "".join(
            render_to_string("cart/emails/abandoned_cart_subject.txt", context).splitlines()
        )
        text_body = render_to_string("cart/emails/abandoned_cart.txt", context)
        html_body = render_to_string("cart/emails/abandoned_cart.html", context)
    email = EmailMultiAlternatives(
        subject, text_body, settings.DEFAULT_FROM_EMAIL, [customer.email]
    )
    email.attach_alternative(html_body, "text/html")
    email.send()
    Cart.objects.filter(pk=cart_id, abandoned_email_sent_at__isnull=True).update(
        abandoned_email_sent_at=timezone.now()
    )
