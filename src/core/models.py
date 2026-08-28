import uuid

from django.db import models


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class OutboxMessage(TimestampedModel):
    """A side effect written in the same transaction as the business change (ADR 0004)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task_name = models.CharField(max_length=255)
    payload = models.JSONField(default=dict)
    published_at = models.DateTimeField(null=True, default=None)
    failed_at = models.DateTimeField(null=True, default=None)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")

    class Meta:
        # The dispatcher reads rows that are neither published nor given up on, and
        # nothing else. They stay a vanishing fraction of the table, so a full index
        # would grow with the whole delivery history to answer a query that never
        # looks at it. The condition tracks the dispatcher's filter exactly.
        indexes = [
            models.Index(
                fields=["created_at"],
                condition=models.Q(published_at__isnull=True, failed_at__isnull=True),
                name="outbox_pending_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.task_name} {self.id}"
