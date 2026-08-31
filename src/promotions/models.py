"""A discount code and the record of every order that spent one.

Two rules shape this module, and both are the rule the warehouse learned in ADR 0003.
A code's remaining uses are counted from rows rather than kept in a column somebody
decrements: a counter cannot say who spent the code or when, it cannot be made
idempotent, and read-then-write on it under two concurrent checkouts spends the last
use twice. And the arithmetic of what a redemption is worth is settled by the order it
belongs to, not here -- orders_order.discount_amount is the frozen figure, policed by
order_total_matches_its_parts, and nothing in this module holds a second copy of it.
"""

from typing import Any

from django.conf import settings
from django.db import models
from django.db.models.functions import Upper

from core.models import TimestampedModel
from orders.models import Order


def canonical_code(code: str) -> str:
    """The one form of a code every read and every write agrees on: trimmed, uppercase.

    Uppercase rather than ADR 0008's lowercase, and that is the only difference: a
    discount code is printed on a leaflet and read back off it, where upper case is the
    convention, and nobody has ever seen an email address written that way. What matters
    is that there is a single form, that the model writes it, and that the database
    indexes the same function of it, so no write can leave two rows that a customer
    would think were one code.
    """
    return code.strip().upper()


class DiscountCode(TimestampedModel):
    """One campaign: what it takes off, for how long, and how often it may be spent.

    A code is either a percentage or a fixed amount, never both and never neither. The
    two are separate columns rather than one value beside a kind discriminator, because
    they are not the same kind of number: a percentage is dimensionless and can never
    exceed a hundred, while a fixed amount is money in the shop's currency with no upper
    bound at all. Held in one column, neither range could be stated to the database
    without an OR over the discriminator, and every reader of that column would have to
    look at a second one before it knew what it was holding. Two columns let the
    database state each rule where the rule belongs, and reduce "exactly one of them" to
    a single check the table enforces on its own.
    """

    # No unique=True beside the functional index below, and that is where this parts
    # company with ADR 0008. A user's email carries both because a login is
    # WHERE email = %s -- an exact match that an index over a function of the column
    # cannot answer -- and because USERNAME_FIELD requires it. Nothing looks a discount
    # code up exactly: every lookup goes through promotions.selectors and matches on
    # UPPER(code), so one index serves the uniqueness and the query together. It is
    # there for the uniqueness first: at fifty campaigns the planner sequentially scans
    # the table and is right to, and it only becomes an index scan somewhere on the way
    # to the twenty thousand a shop mailing a single-use code to every subscriber would
    # have, which is where it was measured.
    code = models.CharField(max_length=32)
    percent_off = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True, default=None
    )
    amount_off = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True, default=None
    )
    valid_from = models.DateTimeField()
    # Required rather than nullable. A campaign that never ends is a code that leaks and
    # then goes on costing the shop money, and stopping one now already has an answer
    # that needs no second column: move this date. A null would buy nothing but a branch
    # in the one place that decides whether a code may still be spent.
    valid_until = models.DateTimeField()
    # Both limits are required, for the same reason: an uncapped code is how a shop
    # finds out that a leak is expensive. A campaign that wants an effectively open cap
    # says so with a large number, and the checkout keeps one unconditional rule rather
    # than two.
    usage_limit = models.IntegerField()
    per_customer_limit = models.IntegerField(default=1)
    # Compared against the items subtotal and never against the total: shipping is
    # outside what a discount applies to, so it cannot be what qualifies an order for
    # one either.
    minimum_order_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        # A total order for the admin's paginated change list, newest campaign first.
        ordering = ["-valid_from", "-id"]
        constraints = [
            # The other half of canonical_code above, and the half that holds for a
            # write that never went through save(). Two rows differing only in case
            # would be one code to every customer who typed it and two to the shop.
            models.UniqueConstraint(Upper("code"), name="discount_code_ci_unique"),
            # An empty code is one nobody can be given and every empty input matches.
            models.CheckConstraint(condition=~models.Q(code=""), name="discount_code_not_empty"),
            # Exactly one of the two, which is what makes "a percentage or a fixed
            # amount" a fact about the row instead of a convention the services keep.
            models.CheckConstraint(
                condition=(
                    models.Q(percent_off__isnull=False, amount_off__isnull=True)
                    | models.Q(percent_off__isnull=True, amount_off__isnull=False)
                ),
                name="discount_code_percentage_or_amount",
            ),
            models.CheckConstraint(
                condition=models.Q(percent_off__isnull=True)
                | models.Q(percent_off__gt=0, percent_off__lte=100),
                name="discount_code_percentage_within_bounds",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_off__isnull=True) | models.Q(amount_off__gt=0),
                name="discount_code_amount_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(valid_until__gt=models.F("valid_from")),
                name="discount_code_window_ordered",
            ),
            # IntegerField with a named check rather than a positive field, for the
            # reason the stock ledger gives: the rule then has a name a test can point
            # at, and zero is refused along with the negatives instead of being the one
            # useless value the column still accepts.
            models.CheckConstraint(
                condition=models.Q(usage_limit__gt=0), name="discount_code_usage_limit_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(per_customer_limit__gt=0),
                name="discount_code_per_customer_limit_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(minimum_order_value__gte=0),
                name="discount_code_minimum_not_negative",
            ),
        ]

    def __str__(self) -> str:
        return self.code

    def clean(self) -> None:
        super().clean()
        self.code = canonical_code(self.code)

    def save(self, *args: Any, **kwargs: Any) -> None:
        # clean() runs only where something calls full_clean(), which the admin does and
        # a service does not. Neither may store a code in a form no lookup will match.
        self.code = canonical_code(self.code)
        super().save(*args, **kwargs)


class DiscountRedemption(TimestampedModel):
    """One order's use of one code: who spent it, on what, and whether it came back.

    This is what usage_limit and per_customer_limit are measured against, counted under
    the code's row lock while an order is being placed. released_at is written when the
    order is cancelled -- the customer never received the goods, so the code was not
    spent -- and a released row stops counting without ceasing to record that this order
    once carried this code.
    """

    discount_code = models.ForeignKey(
        DiscountCode, on_delete=models.PROTECT, related_name="redemptions"
    )
    # One to one, and that is the whole of what makes a retried checkout spend one use.
    # place_order is idempotent by key, so one key places at most one order
    # (order_idempotency_key_unique); this makes one order hold at most one redemption.
    # The two constraints chain, and neither is a check the application performs and
    # could lose a race over.
    #
    # PROTECT rather than CASCADE: an order is never deleted -- orders.admin refuses it
    # to everybody, superusers included -- and a redemption is the shop's own record of
    # money it gave away.
    order = models.OneToOneField(
        Order, on_delete=models.PROTECT, related_name="discount_redemption"
    )
    # Copied from the order rather than reached through it. The per-customer limit is
    # counted inside the transaction that places an order, while the code's row lock is
    # held, and making that count join orders_order would put the busiest table in the
    # shop inside the shortest critical section in it.
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="discount_redemptions"
    )
    released_at = models.DateTimeField(null=True, default=None)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            # The two queries the checkout runs under the code's row lock: how many
            # uses of this code are outstanding, and how many of those are this
            # customer's. Both lead on the same column, so one index answers them both,
            # and it is partial because a released redemption is never counted.
            #
            # Measured on 200 000 redemptions over 20 000 campaigns, one busy public
            # code holding 50 010 of them with one in ten given back -- the shape a shop
            # running a single campaign at a time actually has. The outstanding count
            # went from a bitmap heap scan over 520 buffers in 5.0 ms to an index-only
            # scan over 54 in 2.6 ms, with the 10 000 released rows never fetched from
            # the heap at all; the per-customer count went from 43 buffers to 3. Both
            # run inside the transaction that holds the campaign's row lock, which is
            # the most contended section of the checkout, so buffers saved here are held
            # locks shortened. The index is 5.5 MB at that size.
            models.Index(
                fields=["discount_code", "customer"],
                condition=models.Q(released_at__isnull=True),
                name="redemption_outstanding_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.discount_code_id} on {self.order_id}"
