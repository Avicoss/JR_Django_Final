from typing import Any

from django.db import transaction

from core.exceptions import InvariantViolation
from core.models import OutboxMessage


def enqueue_message(task_name: str, payload: dict[str, Any]) -> OutboxMessage:
    """Record a side effect for the dispatcher to publish; nothing reaches the broker here.

    The payload is handed to the consumer as keyword arguments, next to a message_id it
    uses to stay idempotent: delivery is at-least-once and a message can arrive twice.
    """
    if not transaction.get_connection().in_atomic_block:
        raise InvariantViolation(
            "enqueue_message must run inside transaction.atomic(), together with the "
            "business change the message describes."
        )
    if "message_id" in payload:
        raise InvariantViolation(
            "message_id is reserved: the dispatcher passes the outbox row identifier "
            "under that name and the consumer keys its idempotency on it."
        )
    return OutboxMessage.objects.create(task_name=task_name, payload=payload)
