from typing import Any

import structlog
from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.models import OutboxMessage

logger = structlog.get_logger(__name__)

OUTBOX_BATCH_SIZE = 100


# mypy sees an untyped decorator here because celery ships no type information.
@shared_task(bind=True, name="core.dispatch_outbox")  # type: ignore[untyped-decorator]
def dispatch_outbox(self: Any) -> int:
    """Publish outbox rows the broker has not accepted yet and return how many went out.

    Rows are locked with SKIP LOCKED so that several dispatchers can run at once without
    two of them claiming the same message.
    """
    published_count = 0
    with transaction.atomic():
        messages = (
            OutboxMessage.objects.select_for_update(skip_locked=True)
            .filter(published_at__isnull=True, failed_at__isnull=True)
            .order_by("created_at")[:OUTBOX_BATCH_SIZE]
        )
        for message in messages:
            try:
                self.app.send_task(
                    message.task_name,
                    # message_id is unpacked last so that a payload key of the same name
                    # cannot displace the identifier the consumer deduplicates on.
                    kwargs={**message.payload, "message_id": str(message.id)},
                )
            # A broker fails in ways this process cannot enumerate. The row carries the
            # failure, stays unpublished and is picked up again on the next run.
            except Exception as exc:
                message.attempts += 1
                message.last_error = f"{type(exc).__name__}: {exc}"
                changed_fields = ["attempts", "last_error", "updated_at"]
                if message.attempts >= settings.OUTBOX_MAX_ATTEMPTS:
                    message.failed_at = timezone.now()
                    changed_fields.append("failed_at")
                message.save(update_fields=changed_fields)
                logger.warning(
                    "outbox.publish_failed",
                    message_id=str(message.id),
                    task_name=message.task_name,
                    attempts=message.attempts,
                    given_up=message.failed_at is not None,
                    exc_info=exc,
                )
                continue
            message.published_at = timezone.now()
            message.save(update_fields=["published_at", "updated_at"])
            published_count += 1
    return published_count
