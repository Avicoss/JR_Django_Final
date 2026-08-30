"""apply_stocktake as a service: what it turns a counted number into, and what it refuses.

What the warehouse sees when it runs the action lives in test_stock_admin_actions.py.
These are the two things the admin cannot reach and that a second caller one day would:
the narrowness of the one refusal this service translates, and the figures that refusal
has to carry for anybody to be told anything useful.
"""

import pytest
from django.db import IntegrityError

from catalog.tests.factories import ProductVariantFactory
from inventory.models import MovementKind, StockItem
from inventory.services import StocktakeBelowReservation, apply_stocktake, record_movement

pytestmark = pytest.mark.django_db


def test_a_refusal_that_is_not_about_a_reservation_is_not_dressed_up_as_one() -> None:
    """The form asks for a count of zero or more and a negative one never reaches here,
    so this is a caller's bug -- and a bug reported to the warehouse as "release your
    reservations first" is a bug nobody ever finds. The same narrowness reserve_stock
    keeps for the same reason.
    """
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 5, note="opening balance")

    with pytest.raises(IntegrityError, match="stock_on_hand_not_negative"):
        apply_stocktake(variant, -3)


def test_the_refusal_carries_the_sku_the_count_and_what_was_promised() -> None:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 6, note="opening balance")
    record_movement(variant, MovementKind.RESERVATION, 5, note="an open order")

    with pytest.raises(StocktakeBelowReservation) as refusal:
        apply_stocktake(variant, 2)

    assert refusal.value.variant_sku == variant.sku
    assert refusal.value.counted_quantity == 2
    assert refusal.value.reserved == 5
    stock_item = StockItem.objects.get(variant=variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (6, 5)
