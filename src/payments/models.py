"""A payment is a record of money the gateway said had moved, kept apart from the order."""

from django.db import models
from django.utils.translation import gettext_lazy as _

from core.models import TimestampedModel
from orders.models import Order


class PaymentStatus(models.TextChoices):
    SUCCEEDED = "succeeded", _("Succeeded")
    FAILED = "failed", _("Failed")


class Payment(TimestampedModel):
    """One notification from the gateway, recorded as the money it says did or did not move.

    An order has as many of these as it had attempts. A declined card and the successful
    retry after it are two rows, not one order status overwritten twice, which is what
    ADR 0006 means by payment state tracked separately: the order says whether the shop
    has been paid, and these rows say by what and how it went, which is the only place a
    refund can later read what there is to give back.

    There is no state machine over `status` and no pending row waiting to be filled in.
    A row is written when the outcome is already known, in the transaction that acts on
    it, and it is never updated afterwards except to clear `needs_manual_review`. That is
    also what makes the constraint below the whole of the idempotency: a repeated
    notification is a repeated INSERT, and PostgreSQL is what refuses it.
    """

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="payments")
    status = models.CharField(max_length=20, choices=PaymentStatus.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    # Copied off the notification rather than read from the order or the settings: what
    # this row has to keep saying is what the gateway reported, including on the day the
    # two disagree, which is exactly the day somebody reads this table.
    currency = models.CharField(max_length=3)
    # The gateway's name for the attempt, handed out when the intent was created. Not
    # unique: a gateway may report on one payment more than once, and this column is the
    # thread back to the attempt rather than the thing that makes a repeat a repeat.
    provider_payment_id = models.CharField(max_length=128)
    # The gateway's name for the notification, and the reason this table is safe to
    # write from a public endpoint. Delivery is at-least-once (ADR 0004), so the same
    # notification arriving twice is designed behaviour: the second INSERT loses to the
    # unique index below and the shop acknowledges it without acting on it again.
    provider_event_id = models.CharField(max_length=128)
    # Money arrived for an order that was in no position to receive it -- cancelled
    # while the customer was paying, or already paid by another attempt. The money is
    # real and the order is not going to be moved, so the discrepancy is recorded and
    # made loud instead. Refunding is a decision about money and belongs to a person
    # with a policy, not to this code (task 3.7).
    needs_manual_review = models.BooleanField(default=False)
    # Set by payments.tasks.send_payment_confirmation once the email has actually gone
    # out, never by anything else. Delivery is at-least-once (ADR 0004): the same
    # message can reach the consumer twice, and this column, checked before sending and
    # written after, is what makes the second arrival a no-op instead of a second email.
    confirmation_email_sent_at = models.DateTimeField(null=True, default=None)

    class Meta:
        # Newest first: the admin opens on this table to answer "did this order pay",
        # and the answer is almost always the last row.
        ordering = ["-created_at", "-id"]
        constraints = [
            # Named rather than left to unique=True on the field, because the webhook has
            # to recognise this one refusal by name out of psycopg's diagnostics and
            # answer it with the payment that already exists. A generated name would
            # work until somebody renamed the column.
            models.UniqueConstraint(
                fields=["provider_event_id"], name="payment_provider_event_id_unique"
            ),
            models.CheckConstraint(
                condition=models.Q(amount__gte=0), name="payment_amount_not_negative"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.provider_payment_id} {self.status}"


class PaymentAttempt(TimestampedModel):
    """One "I am going to pay for this now", kept so that pressing the button twice is once.

    A gateway takes an idempotency key with every request to open a payment and gives
    back the payment it already opened under that key rather than a second one. That
    only helps if the shop can produce the same key again, which means the key has to
    outlive the request that drew it -- hence a row, and hence the constraint below.
    Without it a customer who double-clicks, or who comes back to the order page and
    presses again, has two payments open at the gateway and can be charged for both.

    The row is closed when a notification for its order arrives, whatever that
    notification says. A declined card therefore leaves the order free to open a fresh
    attempt with a fresh key, which is what a retry after a decline needs: reusing the
    key of a payment the gateway has already refused would only fetch back the refusal.
    """

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="payment_attempts")
    # What the gateway is asked to be idempotent on. Thirty-two bytes from the system
    # CSPRNG: it authorises opening a payment against this order, so it has to be
    # unguessable and not merely unique.
    idempotency_key = models.CharField(max_length=64)
    resolved_at = models.DateTimeField(null=True, default=None)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            # Partial, and that is the whole design: one attempt may be open per order,
            # and any number may be closed. A plain unique index on order_id would let
            # the customer open one payment ever, so a declined card would end the sale.
            #
            # Named because start_payment recognises this one refusal out of psycopg's
            # diagnostics and answers it with the attempt that won.
            models.UniqueConstraint(
                fields=["order"],
                condition=models.Q(resolved_at__isnull=True),
                name="one_open_payment_attempt_per_order",
            ),
        ]


class UnmatchedReason(models.TextChoices):
    UNKNOWN_ORDER = "unknown_order", _("No order of that number")
    AMOUNT_MISMATCH = "amount_mismatch", _("Not the amount the order owes")


class UnmatchedNotification(TimestampedModel):
    """A properly signed notification the shop could not attribute to anything it sold.

    It is either somebody's money sitting with the gateway against an order this shop
    has no record of, or the two sides disagreeing about what an order costs. Neither is
    something a retry can fix, so the notification is acknowledged rather than refused --
    a 4xx would only buy an endless retry queue that hides real failures in its noise --
    and neither is something code should decide about, so it is written down where a
    person looks instead.

    Deliberately not a Payment with a missing order. Payment.order is not nullable, and
    keeping it that way is what lets the order page, a refund and the revenue figures of
    stage 6 all read that table without asking whether this row is money for something
    the shop actually sold.
    """

    provider_event_id = models.CharField(max_length=128)
    provider_payment_id = models.CharField(max_length=128)
    # A number as the gateway spelled it, not a foreign key: the whole point is that it
    # matches no order, and the mismatch case matches one that owes something else.
    order_number = models.CharField(max_length=32)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)
    is_successful = models.BooleanField()
    reason = models.CharField(max_length=20, choices=UnmatchedReason.choices)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            # The same guarantee the payments table has, for the same reason: delivery is
            # at-least-once, so an unmatched notification arrives again and must not fill
            # this table with one row per delivery.
            models.UniqueConstraint(
                fields=["provider_event_id"], name="unmatched_provider_event_id_unique"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.provider_event_id} {self.reason}"
