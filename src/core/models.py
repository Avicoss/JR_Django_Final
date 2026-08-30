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


# DJ008 asks every model for a __str__. This one is never instantiated -- it has no
# table -- so a method to render an instance with would have nothing to render.
class SalesReport(models.Model):  # noqa: DJ008
    """No table and no rows: the holder of the permission that guards the sales report.

    The admin's analytics page reports on money -- turnover, average order value, the
    products that sell. Gating it on is_staff was right while every staff member was a
    superuser and stopped being right the moment a catalogue editor existed, so it needs
    a permission of its own.

    That permission has nowhere else to live. It is not a right over an order: the
    warehouse holds every order permission there is and still must not read turnover, so
    hanging the codename off Order would put the report inside the one content type the
    roles have to keep it out of, one tick away from being granted by accident. A model
    with managed = False creates no table and nothing to keep in step -- only the content
    type a Permission row is keyed on, which is all this needs.
    """

    class Meta:
        managed = False
        # There is nothing to add, change or delete, so Django's four would be four
        # permissions that grant nothing and can still be ticked in the picker.
        default_permissions = ()
        # Plain English rather than gettext_lazy, as Django's own built-in permission
        # names are: create_permissions writes this string into a column, so a lazy one
        # would store whichever language happened to be active during migrate, and the
        # autodetector -- which compares the lazy value against the string frozen in the
        # migration -- would start reporting a model change the day it was translated.
        permissions = [("view_sales_report", "Can view the sales report")]
