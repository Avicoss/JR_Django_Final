from datetime import timedelta

import structlog
from celery import shared_task
from django.conf import settings
from django.utils import timezone

from cart.services import delete_abandoned_anonymous_carts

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
