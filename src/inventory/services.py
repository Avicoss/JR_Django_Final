"""The only way stock changes: append a movement, then carry the counters with it."""

from django.db import transaction

from catalog.models import ProductVariant
from inventory.models import MovementKind, StockItem, StockMovement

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
