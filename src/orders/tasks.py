from datetime import timedelta

import structlog
from celery import shared_task
from django.conf import settings
from django.utils import timezone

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
