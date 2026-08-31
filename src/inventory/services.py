"""Everything that changes stock: the ledger write primitive and the operations on it.

Reserving and releasing walk several stock rows and take a row lock on each one. They
take them in a single fixed order for every caller -- see `_in_lock_order`, which is the
most important function in this module.

Nothing here knows what an order is. These are warehouse operations over a set of lines,
and deciding when to apply one -- at checkout, on a cancellation, when an unpaid order
runs out of time -- belongs to the module that owns the order (ADR 0003). Receiving a
delivery is `record_movement` with MovementKind.RECEIPT and needs nothing else; a
stocktake needs `apply_stocktake`, because turning a counted number into a movement is a
read of the level followed by a write of it and therefore has to happen under the lock.
"""

from collections.abc import Sequence

import psycopg
from django.db import IntegrityError, transaction

from catalog.models import ProductVariant
from core.exceptions import InsufficientResource
from inventory.models import MovementKind, StockItem, StockMovement

# What a caller asks to reserve or release: a variant and how many of it. A cart line
# and an order line each become one of these, and neither model is imported here.
StockLine = tuple[ProductVariant, int]

# The constraint that says a variant cannot promise more than it holds. Reserving is the
# one place its refusal means something a customer can be told, so it is the one name
# translated below; every other refusal from the ledger is a defect and stays an error.
OVER_RESERVATION_CONSTRAINT = "stock_reserved_within_on_hand"

# What one unit of each kind does to (quantity_on_hand, quantity_reserved). Every
# direction is in this table because quantity itself never carries one.
_COUNTER_DELTAS: dict[MovementKind, tuple[int, int]] = {
    MovementKind.RECEIPT: (1, 0),
    MovementKind.RETURN: (1, 0),
    MovementKind.STOCKTAKE_SURPLUS: (1, 0),
    MovementKind.STOCKTAKE_SHORTAGE: (-1, 0),
    MovementKind.RESERVATION: (0, 1),
    MovementKind.RELEASE: (0, -1),
    MovementKind.SHIPMENT: (-1, -1),
}


class InsufficientStock(InsufficientResource):
    """A reservation asked for more of a variant than the warehouse is able to promise.

    Carries the line it refused on and the figure it refused against, because a customer
    at the checkout has to be told which item failed and how many are left. Reading
    either back out of the message string, or asking the warehouse a second time from
    the view, would answer from a different moment than the one that said no.
    """

    def __init__(self, variant_sku: str, requested: int, available: int) -> None:
        super().__init__(f"{variant_sku}: {requested} requested, only {available} available")
        self.variant_sku = variant_sku
        self.requested = requested
        self.available = available


class StocktakeBelowReservation(InsufficientResource):
    """A count came out lower than what open orders have already been promised.

    The database refuses that write -- `stock_reserved_within_on_hand` is the same
    constraint that bans overselling, read from the other end -- and this is what the
    refusal means to the person who counted: the shelf disagrees with the shop's
    promises, and the reservations have to be released before the level can come down.

    Carries the sku and the reservation it collided with for the reason InsufficientStock
    carries its figures: the caller has to name the variant and the number, and reading
    either back out of a message string, or asking the warehouse a second time, would
    answer from a different moment than the one that said no.
    """

    def __init__(self, variant_sku: str, counted_quantity: int, reserved: int) -> None:
        super().__init__(
            f"{variant_sku}: {counted_quantity} counted, {reserved} reserved for open orders"
        )
        self.variant_sku = variant_sku
        self.counted_quantity = counted_quantity
        self.reserved = reserved


def record_movement(
    variant: ProductVariant,
    kind: MovementKind,
    quantity: int,
    note: str = "",
) -> StockMovement:
    """Append one movement to the ledger and move the cached counters with it.

    What the counters are allowed to become is decided by the check constraints on
    StockItem rather than here, so an over-reservation arrives as an IntegrityError
    and takes the movement down with it. This is the write primitive only: reserving
    for a checkout, releasing on cancellation and timing reservations out belong to
    the ordering flow that calls it.
    """
    on_hand_delta, reserved_delta = _COUNTER_DELTAS[kind]
    with transaction.atomic():
        StockItem.objects.get_or_create(variant=variant)
        # Read again, this time under the lock. Whatever get_or_create returned is
        # dropped on purpose: counters read before the row is locked are already stale
        # by the time they are written back, and that read-then-write is precisely the
        # race that sells the last unit twice.
        stock_item = StockItem.objects.select_for_update().get(variant=variant)
        movement = StockMovement.objects.create(
            stock_item=stock_item, kind=kind, quantity=quantity, note=note
        )
        stock_item.quantity_on_hand += on_hand_delta * quantity
        stock_item.quantity_reserved += reserved_delta * quantity
        stock_item.save(update_fields=["quantity_on_hand", "quantity_reserved", "updated_at"])
    return movement


def reserve_stock(lines: Sequence[StockLine], note: str = "") -> None:
    """Promise a whole checkout to its customer, or promise none of it.

    One transaction covers the entire set. A cart whose third line is short leaves the
    first two unreserved as well, because an order holding stock for only part of itself
    can neither be shipped nor be cancelled with the shop's books coming out even.

    Raises InsufficientStock, naming the line that could not be met. This is where the
    ledger's IntegrityError becomes a domain answer: the write primitive has no view on
    what a refusal means, but a checkout does -- the shelf is empty, the customer is
    told, and nothing has gone wrong (ADR 0003).
    """
    with transaction.atomic():
        for variant, quantity in _in_lock_order(lines):
            try:
                record_movement(variant, MovementKind.RESERVATION, quantity, note=note)
            except IntegrityError as refusal:
                if _refused_by(refusal) != OVER_RESERVATION_CONSTRAINT:
                    raise
                # record_movement's own atomic block is a savepoint inside this one, so
                # the write it refused has been rolled back to that savepoint and this
                # transaction can still be queried. Reading the shelf again is what
                # lets the refusal carry a number; raising then takes the rest down.
                raise InsufficientStock(variant.sku, quantity, _available_for(variant)) from refusal


def release_reservation(lines: Sequence[StockLine], note: str = "") -> None:
    """Give back exactly what was reserved, in the same lock order the reservation used.

    Nothing is translated into a domain error here. Reserving is all or nothing, so an
    order's lines and its reservation movements always match one another; a release the
    ledger refuses means they have stopped matching, and that is a defect to be seen
    rather than an outcome to be handled.
    """
    with transaction.atomic():
        for variant, quantity in _in_lock_order(lines):
            record_movement(variant, MovementKind.RELEASE, quantity, note=note)


def apply_stocktake(
    variant: ProductVariant, counted_quantity: int, note: str = ""
) -> StockMovement | None:
    """Record the difference between a counted shelf and what the ledger believed.

    The count itself is never written. What is appended is the correction that explains
    it -- a surplus or a shortage, both positive, because the kind carries the direction
    (ADR 0003) -- so the level stays a number the movements add up to. A count that
    agrees with the ledger records nothing and returns None: zero is not a legal
    movement quantity, and "nothing happened" is also the truth.

    The lock is taken here rather than left to record_movement, which takes it again
    inside this transaction at no cost. Reading the level and then writing a difference
    derived from it is exactly the read-then-write that has to happen under one lock; a
    receipt taken between the two would otherwise be counted twice or not at all.

    Raises StocktakeBelowReservation when the correction would push the shelf under what
    open orders hold. Translating that refusal is the caller's job everywhere else in
    this module, but a stocktake has only one thing the constraint can mean, and every
    caller would write the same handler.
    """
    with transaction.atomic():
        # get_or_create first, for the reason record_movement gives: a variant the
        # warehouse has never held has no row to lock, and counting one onto the shelf
        # for the first time is exactly when that happens.
        StockItem.objects.get_or_create(variant=variant)
        stock_item = StockItem.objects.select_for_update().get(variant=variant)
        difference = counted_quantity - stock_item.quantity_on_hand
        if difference == 0:
            return None
        kind = MovementKind.STOCKTAKE_SURPLUS if difference > 0 else MovementKind.STOCKTAKE_SHORTAGE
        try:
            return record_movement(variant, kind, abs(difference), note=note)
        except IntegrityError as refusal:
            if _refused_by(refusal) != OVER_RESERVATION_CONSTRAINT:
                raise
            # quantity_reserved as it was read under this lock: record_movement's own
            # atomic block is a savepoint inside this one, so its write is gone but
            # nothing this transaction read before it has changed.
            raise StocktakeBelowReservation(
                variant.sku, counted_quantity, stock_item.quantity_reserved
            ) from refusal


def _in_lock_order(lines: Sequence[StockLine]) -> list[StockLine]:
    """The one order every caller takes stock row locks in: by variant id, ascending.

    Do not drop this sort, and do not let it follow the caller's own order. Reserving a
    cart takes one row lock per line, one after another, and two checkouts holding the
    same two variants in opposite orders would each end up holding the row the other is
    waiting for. Postgres breaks that tie by killing one of the transactions, and a
    customer is told the shop failed for a reason that has nothing to do with them or
    with the stock. A single global order over the rows makes that impossible rather
    than merely rare, and the primary key is the one key every caller can sort on
    without asking the database anything first.
    """
    return sorted(lines, key=lambda line: line[0].pk)


def _refused_by(error: IntegrityError) -> str | None:
    """The constraint Postgres named when it refused a write, if it named one.

    Read out of the driver's diagnostics rather than matched in the message text, so
    that catching one refusal cannot quietly start catching another. An error the
    driver did not raise carries no diagnostics and is therefore never the one being
    looked for.
    """
    cause = error.__cause__
    return cause.diag.constraint_name if isinstance(cause, psycopg.Error) else None


def _available_for(variant: ProductVariant) -> int:
    # first() rather than get(): the stock row may itself have been created inside the
    # savepoint that was just rolled back, and a variant the ledger has never touched
    # has nothing available either, which is the same answer.
    stock_item = StockItem.objects.filter(variant=variant).first()
    return stock_item.quantity_available if stock_item is not None else 0
