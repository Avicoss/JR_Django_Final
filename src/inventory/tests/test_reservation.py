import contextlib
import re
import threading

import pytest
from django.db import IntegrityError, connection
from django.test.utils import CaptureQueriesContext

from catalog.models import ProductVariant
from catalog.tests.factories import ProductVariantFactory
from inventory import services
from inventory.models import MovementKind, StockItem, StockMovement
from inventory.services import (
    InsufficientStock,
    StockLine,
    record_movement,
    release_reservation,
    reserve_stock,
)
from inventory.tests.test_ledger import replay_from_zero

LOCKED_VARIANT_ID = re.compile(r'"variant_id" = (\d+)')


def a_variant_holding(quantity_on_hand: int) -> ProductVariant:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, quantity_on_hand, note="opening balance")
    return variant


def counters_of(variants: list[ProductVariant]) -> dict[str, tuple[int, int]]:
    return {
        stock_item.variant.sku: (stock_item.quantity_on_hand, stock_item.quantity_reserved)
        for stock_item in StockItem.objects.filter(variant__in=variants).select_related("variant")
    }


def reservations_of(variant: ProductVariant) -> int:
    return StockMovement.objects.filter(
        stock_item__variant=variant, kind=MovementKind.RESERVATION
    ).count()


@pytest.mark.django_db
def test_a_whole_cart_is_reserved_in_one_go() -> None:
    rod = a_variant_holding(5)
    reel = a_variant_holding(3)

    reserve_stock([(rod, 2), (reel, 1)], note="order ABCDE-12345")

    assert counters_of([rod, reel]) == {rod.sku: (5, 2), reel.sku: (3, 1)}
    assert StockMovement.objects.filter(kind=MovementKind.RESERVATION).count() == 2


@pytest.mark.django_db
def test_stock_rows_are_locked_by_ascending_variant_id_whatever_order_the_cart_is_in() -> None:
    # The deadlock test below is the one that proves this matters. This one is the cheap
    # guard that fails in a single thread the moment the sort is taken out.
    first, second, third = (a_variant_holding(5) for _ in range(3))
    shuffled = [(third, 1), (first, 1), (second, 1)]

    with CaptureQueriesContext(connection) as captured:
        reserve_stock(shuffled, note="order ABCDE-12345")

    locked_variant_ids = [
        int(match.group(1))
        for query in captured.captured_queries
        if "FOR UPDATE" in query["sql"]
        for match in [LOCKED_VARIANT_ID.search(query["sql"])]
        if match is not None
    ]
    assert locked_variant_ids == [first.pk, second.pk, third.pk]


@pytest.mark.django_db
def test_a_cart_with_one_line_short_reserves_nothing_at_all() -> None:
    # The short line is created last, so the fixed lock order puts it last as well and
    # two lines are already reserved when it fails. That is the case worth testing: the
    # refusal has to take back work this transaction had already done.
    plenty = a_variant_holding(10)
    also_plenty = a_variant_holding(10)
    short = a_variant_holding(1)

    with pytest.raises(InsufficientStock):
        reserve_stock([(plenty, 2), (short, 3), (also_plenty, 1)], note="order ABCDE-12345")

    assert counters_of([plenty, also_plenty, short]) == {
        plenty.sku: (10, 0),
        also_plenty.sku: (10, 0),
        short.sku: (1, 0),
    }
    assert not StockMovement.objects.filter(kind=MovementKind.RESERVATION).exists()


@pytest.mark.django_db
def test_the_refusal_names_the_variant_and_how_many_were_left() -> None:
    variant = a_variant_holding(4)
    record_movement(variant, MovementKind.RESERVATION, 3, note="somebody else's order")

    with pytest.raises(InsufficientStock) as refusal:
        reserve_stock([(variant, 2)], note="order ABCDE-12345")

    assert refusal.value.variant_sku == variant.sku
    assert refusal.value.requested == 2
    assert refusal.value.available == 1
    assert variant.sku in str(refusal.value)
    assert "only 1 available" in str(refusal.value)


@pytest.mark.django_db
def test_a_variant_the_warehouse_has_never_held_is_refused_with_nothing_available() -> None:
    variant = ProductVariantFactory.create()

    with pytest.raises(InsufficientStock) as refusal:
        reserve_stock([(variant, 1)], note="order ABCDE-12345")

    assert refusal.value.available == 0
    assert not StockItem.objects.filter(variant=variant).exists()


@pytest.mark.django_db
def test_a_refusal_that_is_not_about_stock_is_not_dressed_up_as_one() -> None:
    # The translation below is deliberately narrow: only the constraint that means "the
    # shelf cannot cover this" becomes a domain answer. A quantity of nothing is a
    # caller's bug, and a bug reported to a customer as "out of stock" is a bug nobody
    # ever finds.
    variant = a_variant_holding(5)

    with pytest.raises(IntegrityError, match="movement_quantity_positive"):
        reserve_stock([(variant, 0)], note="order ABCDE-12345")


@pytest.mark.django_db
def test_releasing_a_reservation_returns_the_counters_to_where_they_were() -> None:
    rod = a_variant_holding(5)
    reel = a_variant_holding(7)
    lines: list[StockLine] = [(rod, 2), (reel, 3)]
    before_the_order = counters_of([rod, reel])

    reserve_stock(lines, note="order ABCDE-12345")
    assert counters_of([rod, reel]) == {rod.sku: (5, 2), reel.sku: (7, 3)}

    release_reservation(lines, note="order ABCDE-12345 cancelled")

    assert counters_of([rod, reel]) == before_the_order


@pytest.mark.django_db
def test_reserving_and_releasing_leave_the_ledger_explaining_the_counters() -> None:
    rod = a_variant_holding(5)
    reel = a_variant_holding(7)

    reserve_stock([(rod, 2), (reel, 3)], note="order ABCDE-12345")
    reserve_stock([(rod, 1)], note="order FGHJK-67890")
    release_reservation([(rod, 2), (reel, 3)], note="order ABCDE-12345 cancelled")

    for variant in (rod, reel):
        stock_item = StockItem.objects.get(variant=variant)
        assert (
            stock_item.quantity_on_hand,
            stock_item.quantity_reserved,
        ) == replay_from_zero(stock_item)
    assert StockItem.objects.get(variant=rod).quantity_reserved == 1
    assert StockItem.objects.get(variant=reel).quantity_reserved == 0


@pytest.mark.django_db(transaction=True)
def test_two_checkouts_holding_the_same_variants_in_opposite_orders_do_not_deadlock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reason `_in_lock_order` exists. Take the sort out and this hangs, then fails.

    Two customers check out carts made of the same two variants, listed the other way
    round. Without one fixed order over the rows each transaction ends up holding the
    row the other is waiting for, Postgres kills one of them, and a customer is told the
    shop failed for a reason that has nothing to do with them.
    """
    first, second = sorted(
        (a_variant_holding(5), a_variant_holding(5)), key=lambda variant: variant.pk
    )
    both_threads_hold_a_row = threading.Barrier(2)
    paused_already = threading.local()
    record_one_movement = services.record_movement

    def pause_once_a_row_is_held(
        variant: ProductVariant, kind: MovementKind, quantity: int, note: str = ""
    ) -> StockMovement:
        movement = record_one_movement(variant, kind, quantity, note=note)
        if not getattr(paused_already, "in_this_thread", False):
            paused_already.in_this_thread = True
            # Held open so that a cross-ordered pair is provably interleaved rather
            # than merely racing. With the sort in place the two threads can never both
            # arrive here -- the second is queued behind the first one's row lock and
            # has recorded nothing yet -- so this wait is meant to time out, and what
            # the test then proves is that both reservations finish anyway.
            with contextlib.suppress(threading.BrokenBarrierError):
                both_threads_hold_a_row.wait(timeout=2)
        return movement

    monkeypatch.setattr(services, "record_movement", pause_once_a_row_is_held)

    outcome: dict[str, BaseException | None] = {}

    def reserve(contender: str, lines: list[StockLine]) -> None:
        try:
            reserve_stock(lines, note=contender)
            outcome[contender] = None
        # Broad on purpose and only here: the thread has to hand whatever went wrong
        # back to the assertions below, which are where a human sees it.
        except Exception as failure:
            outcome[contender] = failure
        finally:
            connection.close()

    threads = [
        threading.Thread(target=reserve, args=("forwards", [(first, 1), (second, 1)])),
        threading.Thread(target=reserve, args=("backwards", [(second, 1), (first, 1)])),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not any(thread.is_alive() for thread in threads), "a reservation never finished"
    assert outcome["forwards"] is None, outcome["forwards"]
    assert outcome["backwards"] is None, outcome["backwards"]
    assert counters_of([first, second]) == {first.sku: (5, 2), second.sku: (5, 2)}


@pytest.mark.django_db(transaction=True)
def test_fifty_checkouts_racing_for_the_last_unit_leave_exactly_one_winner() -> None:
    variant = a_variant_holding(1)
    contenders = 50
    everybody_ready = threading.Barrier(contenders)
    outcomes: list[BaseException | None] = []
    recording = threading.Lock()

    def reserve_the_last_unit() -> None:
        failure: BaseException | None = None
        try:
            everybody_ready.wait(timeout=30)
            reserve_stock([(variant, 1)], note="checkout")
        # Broad on purpose and only here, for the reason the deadlock test gives.
        except Exception as raised:
            failure = raised
        finally:
            connection.close()
        with recording:
            outcomes.append(failure)

    threads = [threading.Thread(target=reserve_the_last_unit) for _ in range(contenders)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads), "a reservation never finished"
    assert len(outcomes) == contenders
    losers = [outcome for outcome in outcomes if outcome is not None]
    assert len(losers) == contenders - 1
    # Every loser is told the shop is out of that item, not that the shop broke.
    assert all(isinstance(loser, InsufficientStock) for loser in losers), losers

    stock_item = StockItem.objects.get(variant=variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (1, 1)
    assert reservations_of(variant) == 1
