"""Stock is what the ledger says it is. The counters only cache the answer (ADR 0003)."""

from typing import Any

from django.db import models

from catalog.models import ProductVariant
from core.exceptions import InvariantViolation
from core.models import TimestampedModel


class MovementKind(models.TextChoices):
    RECEIPT = "receipt"
    RESERVATION = "reservation"
    RELEASE = "release"
    SHIPMENT = "shipment"
    RETURN = "return"
    # A stocktake that comes out short and one that comes out long are two kinds, not
    # one kind with a sign: they are two different events on the warehouse floor, and
    # splitting them is what keeps quantity positive for every kind without exception.
    STOCKTAKE_SURPLUS = "stocktake_surplus"
    STOCKTAKE_SHORTAGE = "stocktake_shortage"


class StockItem(TimestampedModel):
    """The current position of one sellable variant, cached from its movements.

    Both counters are written only by inventory.services.record_movement, under the
    row lock it takes. Everything that makes them trustworthy is below, in Meta.
    """

    # The stock of a variant, not of a product: a spool size is what runs out (ADR 0009).
    variant = models.OneToOneField(ProductVariant, on_delete=models.CASCADE, related_name="stock")
    quantity_on_hand = models.IntegerField(default=0)
    quantity_reserved = models.IntegerField(default=0)

    class Meta:
        # Two rights of their own rather than change_stockitem. This admin is read-only
        # for everybody including a superuser (ADR 0003), so a change right would be a
        # grant on a form that does not exist, and receiving a delivery and correcting a
        # count are two different jobs on the warehouse floor: a shop can let somebody
        # book in a pallet without letting them write a shortage off. Plain English
        # names, and the action_model shape every custom right in this project has, so
        # that the role table in core's migrations keeps reading the same way throughout.
        permissions = [
            ("receive_stockitem", "Can receive a delivery into stock"),
            ("stocktake_stockitem", "Can correct a stock level from a counted quantity"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity_on_hand__gte=0),
                name="stock_on_hand_not_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity_reserved__gte=0),
                name="stock_reserved_not_negative",
            ),
            # This is the ban on overselling, and it is stated where no code can talk
            # its way past it: whatever the service layer believes, the database will
            # not let more be promised to customers than the shelf actually holds.
            #
            # It also refuses a write-down below what is already reserved, so an
            # administrator correcting the count of a variant with open orders gets an
            # error rather than a silent oversell. Releasing those reservations first
            # is the correct order of work, not a workaround.
            models.CheckConstraint(
                condition=models.Q(quantity_reserved__lte=models.F("quantity_on_hand")),
                name="stock_reserved_within_on_hand",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.variant.sku}: {self.quantity_available} available"

    @property
    def quantity_available(self) -> int:
        # Derived on every read rather than stored: a third counter would be a third
        # number that can drift away from the ledger.
        return self.quantity_on_hand - self.quantity_reserved


# Not a TimestampedModel: updated_at would be a column that is never allowed to change.
class StockMovement(models.Model):
    """One line of the append-only ledger. A stored movement is never edited (ADR 0003)."""

    stock_item = models.ForeignKey(StockItem, on_delete=models.CASCADE, related_name="movements")
    kind = models.CharField(max_length=20, choices=MovementKind.choices)
    # Positive without exception: the kind carries the direction, the sign never does.
    # An IntegerField rather than a positive one so that the rule is a named constraint
    # a test can point at, and so that zero is refused along with the negatives.
    quantity = models.IntegerField()
    # Where the movement came from, in words. The ledger deliberately holds no foreign
    # key to an order: orders depend on stock and not the other way round, and a link
    # back would close a cycle between the two modules. The order side owns that link.
    note = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # A total order, so that a replay of the ledger reads it in the order it was
        # written and two movements of the same second cannot trade places.
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name="movement_quantity_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.quantity}"

    # The database refuses the same update through a BEFORE UPDATE trigger, which also
    # covers what never reaches this method: QuerySet.update, bulk_update, raw SQL.
    # This half is here so that the ordinary path fails with a domain exception rather
    # than with a database error carried up from plpgsql.
    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise InvariantViolation(
                "The stock ledger is append-only: a movement that is already stored "
                "cannot be changed. Record a compensating movement instead."
            )
        super().save(*args, **kwargs)
