import threading
import time

import pytest
from django.db import IntegrityError, connection, transaction

from catalog.tests.factories import ProductVariantFactory
from core.exceptions import InvariantViolation
from inventory.models import MovementKind, StockItem, StockMovement
from inventory.services import record_movement

# Every kind, in an order that leaves both counters somewhere non-obvious.
A_WORKING_WEEK = [
    (MovementKind.RECEIPT, 10),
    (MovementKind.RESERVATION, 4),
    (MovementKind.RELEASE, 1),
    (MovementKind.SHIPMENT, 3),
    (MovementKind.RETURN, 2),
    (MovementKind.STOCKTAKE_SHORTAGE, 1),
    (MovementKind.STOCKTAKE_SURPLUS, 5),
    (MovementKind.RESERVATION, 6),
]


LIFTS_STOCK_ON_HAND = {
    MovementKind.RECEIPT,
    MovementKind.RETURN,
    MovementKind.STOCKTAKE_SURPLUS,
}


def replay_from_zero(stock_item: StockItem) -> tuple[int, int]:
    """Rebuild both counters out of the movements alone, the way reconciliation would.

    Written out here rather than imported from the service on purpose: a replay that
    reused the service's own table would agree with it however wrong they both were.
    """
    on_hand = 0
    reserved = 0
    for movement in stock_item.movements.all():
        if movement.kind in LIFTS_STOCK_ON_HAND:
            on_hand += movement.quantity
        elif movement.kind == MovementKind.STOCKTAKE_SHORTAGE:
            on_hand -= movement.quantity
        elif movement.kind == MovementKind.RESERVATION:
            reserved += movement.quantity
        elif movement.kind == MovementKind.RELEASE:
            reserved -= movement.quantity
        elif movement.kind == MovementKind.SHIPMENT:
            on_hand -= movement.quantity
            reserved -= movement.quantity
        else:
            raise AssertionError(f"the replay has no rule for movement kind {movement.kind}")
    return on_hand, reserved


@pytest.mark.django_db
def test_cached_counters_equal_a_replay_of_the_ledger() -> None:
    variant = ProductVariantFactory.create()
    for kind, quantity in A_WORKING_WEEK:
        record_movement(variant, kind, quantity)

    stock_item = StockItem.objects.get(variant=variant)

    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == replay_from_zero(
        stock_item
    )
    # Spelled out as well, so that a rule broken in the service and in the replay alike
    # cannot make the two agree on a wrong number.
    assert stock_item.quantity_on_hand == 13
    assert stock_item.quantity_reserved == 6
    assert stock_item.quantity_available == 7
    assert stock_item.movements.count() == len(A_WORKING_WEEK)


@pytest.mark.django_db
def test_the_first_movement_opens_the_stock_row() -> None:
    variant = ProductVariantFactory.create()
    assert not StockItem.objects.filter(variant=variant).exists()

    record_movement(variant, MovementKind.RECEIPT, 4, note="opening balance")

    stock_item = StockItem.objects.get(variant=variant)
    assert stock_item.quantity_on_hand == 4
    assert stock_item.quantity_reserved == 0

    movement = stock_item.movements.get()
    assert movement.note == "opening balance"
    assert str(stock_item) == f"{variant.sku}: 4 available"
    assert str(movement) == "receipt 4"


@pytest.mark.django_db
def test_reserving_more_than_is_on_hand_is_refused_by_the_database() -> None:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 3)

    with pytest.raises(IntegrityError, match="stock_reserved_within_on_hand"):
        record_movement(variant, MovementKind.RESERVATION, 4)

    stock_item = StockItem.objects.get(variant=variant)
    assert stock_item.quantity_reserved == 0
    # The refused movement went down with the counter it would have broken.
    assert stock_item.movements.count() == 1


@pytest.mark.django_db
def test_stock_cannot_be_written_down_below_what_is_already_reserved() -> None:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 5)
    record_movement(variant, MovementKind.RESERVATION, 4)

    with pytest.raises(IntegrityError, match="stock_reserved_within_on_hand"):
        record_movement(variant, MovementKind.STOCKTAKE_SHORTAGE, 2, note="quarterly count")

    assert StockItem.objects.get(variant=variant).quantity_on_hand == 5


@pytest.mark.django_db
def test_stock_on_hand_cannot_go_negative() -> None:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 3)

    with pytest.raises(IntegrityError, match="stock_on_hand_not_negative"):
        record_movement(variant, MovementKind.STOCKTAKE_SHORTAGE, 5, note="quarterly count")

    assert StockItem.objects.get(variant=variant).quantity_on_hand == 3


@pytest.mark.django_db
def test_releasing_more_than_is_reserved_is_refused_by_the_database() -> None:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 5)
    record_movement(variant, MovementKind.RESERVATION, 2)

    with pytest.raises(IntegrityError, match="stock_reserved_not_negative"):
        record_movement(variant, MovementKind.RELEASE, 3)

    assert StockItem.objects.get(variant=variant).quantity_reserved == 2


@pytest.mark.django_db
def test_shipment_reduces_both_counters() -> None:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 5)
    record_movement(variant, MovementKind.RESERVATION, 2)
    record_movement(variant, MovementKind.SHIPMENT, 2)

    stock_item = StockItem.objects.get(variant=variant)
    assert stock_item.quantity_on_hand == 3
    assert stock_item.quantity_reserved == 0
    assert stock_item.quantity_available == 3


@pytest.mark.django_db
def test_releasing_a_reservation_gives_the_quantity_back() -> None:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 5)
    record_movement(variant, MovementKind.RESERVATION, 5)
    assert StockItem.objects.get(variant=variant).quantity_available == 0

    record_movement(variant, MovementKind.RELEASE, 5)

    stock_item = StockItem.objects.get(variant=variant)
    assert stock_item.quantity_available == 5
    assert stock_item.quantity_on_hand == 5


@pytest.mark.django_db
def test_a_stored_movement_cannot_be_saved_again() -> None:
    variant = ProductVariantFactory.create()
    movement = record_movement(variant, MovementKind.RECEIPT, 3)

    movement.quantity = 300
    with pytest.raises(InvariantViolation):
        movement.save()

    reloaded = StockMovement.objects.get(pk=movement.pk)
    reloaded.note = "tampered with"
    with pytest.raises(InvariantViolation):
        reloaded.save()

    movement.refresh_from_db()
    assert movement.quantity == 3
    assert movement.note == ""


@pytest.mark.django_db
def test_a_stored_movement_cannot_be_updated_around_the_model() -> None:
    variant = ProductVariantFactory.create()
    movement = record_movement(variant, MovementKind.RECEIPT, 3)

    # QuerySet.update() never calls save(), so this is the database answering, not the
    # model. The atomic block is what lets the test keep querying after the refusal.
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        StockMovement.objects.filter(pk=movement.pk).update(quantity=999)

    movement.refresh_from_db()
    assert movement.quantity == 3


@pytest.mark.django_db
def test_deleting_a_variant_takes_its_ledger_with_it() -> None:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 3)

    # The append-only guard covers UPDATE only. If it ever grows to cover DELETE, the
    # cascade from the variant stops working and this is where that shows up.
    variant.delete()

    assert not StockItem.objects.exists()
    assert not StockMovement.objects.exists()


@pytest.mark.django_db
def test_a_movement_must_carry_a_positive_quantity() -> None:
    variant = ProductVariantFactory.create()

    with pytest.raises(IntegrityError, match="movement_quantity_positive"):
        record_movement(variant, MovementKind.RECEIPT, -5)


@pytest.mark.django_db
def test_a_movement_of_nothing_is_refused() -> None:
    variant = ProductVariantFactory.create()

    with pytest.raises(IntegrityError, match="movement_quantity_positive"):
        record_movement(variant, MovementKind.RECEIPT, 0)


def wait_for_a_session_blocked_on_a_lock(timeout: float = 10.0) -> bool:
    """True once Postgres reports another session waiting on a lock in this database."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            blocked_sessions = cursor.fetchone()
        assert blocked_sessions is not None
        if blocked_sessions[0] > 0:
            return True
        time.sleep(0.02)
    return False


@pytest.mark.django_db(transaction=True)
def test_two_reservations_of_the_last_unit_leave_exactly_one_winner() -> None:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 1)

    holding_the_row = threading.Event()
    may_finish = threading.Event()
    outcome: dict[str, IntegrityError | None] = {}

    def reserve_the_last_unit(contender: str, take_the_row_first: bool) -> None:
        try:
            with transaction.atomic():
                if take_the_row_first:
                    # Hold the row open so that the other contender is provably queued
                    # behind this transaction rather than merely running after it.
                    StockItem.objects.select_for_update().get(variant=variant)
                    holding_the_row.set()
                    may_finish.wait(timeout=10)
                record_movement(variant, MovementKind.RESERVATION, 1)
            outcome[contender] = None
        except IntegrityError as exc:
            outcome[contender] = exc
        finally:
            connection.close()

    first = threading.Thread(target=reserve_the_last_unit, args=("first", True))
    first.start()
    assert holding_the_row.wait(timeout=10)

    second = threading.Thread(target=reserve_the_last_unit, args=("second", False))
    second.start()
    assert wait_for_a_session_blocked_on_a_lock(), "the second reservation never queued"

    may_finish.set()
    first.join(timeout=10)
    second.join(timeout=10)

    assert outcome["first"] is None
    assert isinstance(outcome["second"], IntegrityError)

    stock_item = StockItem.objects.get(variant=variant)
    assert stock_item.quantity_on_hand == 1
    assert stock_item.quantity_reserved == 1
    assert stock_item.quantity_available == 0
    # The receipt and the one reservation that won. The loser left nothing behind.
    assert stock_item.movements.count() == 2
