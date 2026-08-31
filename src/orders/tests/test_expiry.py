import threading
from datetime import timedelta

import pytest
from django.conf import settings
from django.db import connection
from django.test import override_settings
from django.utils import timezone

from core.models import OutboxMessage
from inventory.models import MovementKind, StockItem, StockMovement
from inventory.services import reserve_stock
from inventory.tests.test_ledger import replay_from_zero
from inventory.tests.test_reservation import a_variant_holding, counters_of
from orders import services
from orders.models import Order, OrderStatus
from orders.services import ORDER_CANCELLATION_TASK, cancel_unpaid_order
from orders.tasks import expire_pending_orders
from orders.tests.factories import OrderFactory, OrderItemFactory

TIMEOUT_MINUTES = 30

# Every test that runs the task states the window it is testing against rather than
# leaning on whatever the deployed default happens to be.
within_a_known_timeout = override_settings(PENDING_ORDER_TIMEOUT_MINUTES=TIMEOUT_MINUTES)


def an_order_holding_stock(
    status: str = OrderStatus.PENDING,
    placed_minutes_ago: int = TIMEOUT_MINUTES + 1,
    quantities: tuple[int, ...] = (2,),
) -> Order:
    """An order whose lines are reserved in the ledger, backdated to a chosen age."""
    order = OrderFactory.create(status=status)
    for quantity in quantities:
        variant = a_variant_holding(10)
        OrderItemFactory.create(order=order, variant=variant, quantity=quantity)
    lines = [(item.variant, item.quantity) for item in order.items.select_related("variant")]
    reserve_stock(lines, note=f"order {order.number}")
    # Written past the model: created_at is auto_now_add, so a save would put it back to
    # now and there would be nothing overdue to expire.
    Order.objects.filter(pk=order.pk).update(
        created_at=timezone.now() - timedelta(minutes=placed_minutes_ago)
    )
    return order


def releases_of(order: Order) -> int:
    return StockMovement.objects.filter(
        stock_item__variant__in=[item.variant_id for item in order.items.all()],
        kind=MovementKind.RELEASE,
    ).count()


@within_a_known_timeout
@pytest.mark.django_db
def test_the_timeout_cancels_an_overdue_order_and_gives_its_stock_back() -> None:
    order = an_order_holding_stock()
    variant = order.items.get().variant
    assert StockItem.objects.get(variant=variant).quantity_reserved == 2

    assert expire_pending_orders() == 1

    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    stock_item = StockItem.objects.get(variant=variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (10, 0)
    assert stock_item.movements.filter(kind=MovementKind.RELEASE).get().quantity == 2


@within_a_known_timeout
@pytest.mark.django_db
def test_the_timeout_releases_each_line_by_exactly_what_that_line_reserved() -> None:
    # The invariant the all-or-nothing rule buys: an order's lines and its reservation
    # movements always match, so releasing from the lines releases neither more nor less
    # than was taken. Three different quantities, so a release that used the wrong one
    # cannot come out even by accident.
    order = an_order_holding_stock(quantities=(1, 4, 7))
    variants = [item.variant for item in order.items.select_related("variant")]

    assert expire_pending_orders() == 1

    assert counters_of(variants) == {variant.sku: (10, 0) for variant in variants}
    for variant in variants:
        stock_item = StockItem.objects.get(variant=variant)
        assert (
            stock_item.quantity_on_hand,
            stock_item.quantity_reserved,
        ) == replay_from_zero(stock_item)
    assert {
        movement.quantity for movement in StockMovement.objects.filter(kind=MovementKind.RELEASE)
    } == {1, 4, 7}


@within_a_known_timeout
@pytest.mark.django_db
@pytest.mark.parametrize(
    "status",
    [OrderStatus.PAID, OrderStatus.SHIPPED, OrderStatus.DELIVERED, OrderStatus.CANCELLED],
)
def test_the_timeout_never_touches_an_order_in_any_other_status(status: str) -> None:
    order = an_order_holding_stock(status=status, placed_minutes_ago=TIMEOUT_MINUTES * 100)
    variant = order.items.get().variant

    assert expire_pending_orders() == 0

    order.refresh_from_db()
    assert order.status == status
    assert StockItem.objects.get(variant=variant).quantity_reserved == 2
    assert releases_of(order) == 0


@within_a_known_timeout
@pytest.mark.django_db
def test_an_order_still_inside_the_timeout_window_is_left_alone() -> None:
    order = an_order_holding_stock(placed_minutes_ago=TIMEOUT_MINUTES - 1)

    assert expire_pending_orders() == 0

    order.refresh_from_db()
    assert order.status == OrderStatus.PENDING
    assert releases_of(order) == 0


@within_a_known_timeout
@pytest.mark.django_db
def test_running_the_timeout_a_second_time_changes_nothing() -> None:
    order = an_order_holding_stock()
    assert expire_pending_orders() == 1

    assert expire_pending_orders() == 0

    assert releases_of(order) == 1
    assert StockItem.objects.get(variant=order.items.get().variant).quantity_reserved == 0


@within_a_known_timeout
@pytest.mark.django_db(transaction=True)
def test_an_order_paid_while_the_timeout_was_running_is_not_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Why the status is read a second time, inside the transaction that cancels.

    The task picks up the overdue orders and then works through them one at a time, so
    a payment can land in between. Pending to cancelled and paid to cancelled are both
    legal edges of the state machine, so nothing downstream would object: the shop would
    simply take back the stock of an order it had already been paid for. Only pausing
    is injected below; the decision under test runs for real.
    """
    order = an_order_holding_stock()
    variant = order.items.get().variant
    the_task_has_its_list = threading.Event()
    the_payment_has_landed = threading.Event()
    cancel_one_order = services._cancel_and_release

    def cancel_once_the_payment_has_landed(
        order_id: int, *, cancellable_from: frozenset[str], reason: str
    ) -> bool:
        the_task_has_its_list.set()
        assert the_payment_has_landed.wait(timeout=30)
        return cancel_one_order(order_id, cancellable_from=cancellable_from, reason=reason)

    monkeypatch.setattr(services, "_cancel_and_release", cancel_once_the_payment_has_landed)
    cancelled_by_the_timeout: list[int] = []

    def run_the_timeout() -> None:
        try:
            cancelled_by_the_timeout.append(expire_pending_orders())
        finally:
            connection.close()

    timeout_thread = threading.Thread(target=run_the_timeout)
    timeout_thread.start()
    assert the_task_has_its_list.wait(timeout=30)

    paying = Order.objects.get(pk=order.pk)
    paying.mark_paid()
    paying.save(update_fields=["status", "updated_at"])
    the_payment_has_landed.set()
    timeout_thread.join(timeout=30)

    assert not timeout_thread.is_alive(), "the timeout never finished"
    assert cancelled_by_the_timeout == [0]
    order.refresh_from_db()
    assert order.status == OrderStatus.PAID
    assert StockItem.objects.get(variant=variant).quantity_reserved == 2
    assert releases_of(order) == 0


@within_a_known_timeout
@pytest.mark.django_db(transaction=True)
def test_a_customer_and_the_timeout_cancelling_at_once_release_the_stock_only_once() -> None:
    """Two cancellations of one order, started together, and one release of its stock.

    The customer presses cancel at the moment the minute-by-minute timeout reaches the
    same order. Both go through orders.services, so both take the order row first and
    the stock rows after; the one that loses the optimistic lock on the status has not
    touched the warehouse when it finds out. A second release here would put two units
    back on a shelf that only ever gave up one, which is stock invented out of nothing.
    """
    order = an_order_holding_stock()
    variant = order.items.get().variant
    both_ready = threading.Barrier(2)
    cancelled_by_the_customer: list[bool] = []
    cancelled_by_the_timeout: list[int] = []

    def cancel_as_the_customer() -> None:
        try:
            both_ready.wait(timeout=30)
            # The customer's own service, not a re-spelling of what it does: it takes
            # the same path through _cancel_and_release the timeout takes, so what this
            # test exercises is one lock order and one release rather than two lookalikes.
            cancelled_by_the_customer.append(cancel_unpaid_order(order.pk))
        finally:
            connection.close()

    def run_the_timeout() -> None:
        try:
            both_ready.wait(timeout=30)
            cancelled_by_the_timeout.append(expire_pending_orders())
        finally:
            connection.close()

    threads = [
        threading.Thread(target=cancel_as_the_customer),
        threading.Thread(target=run_the_timeout),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not any(thread.is_alive() for thread in threads), "a cancellation never finished"
    # Both came back with an answer rather than with an exception. Without this the
    # assertions below would also be satisfied by a second release that the ledger's own
    # check constraint killed on its way in: the transaction rolls back, the counters
    # come out right, and the only trace of the defect is a dead thread.
    assert len(cancelled_by_the_customer) == 1, cancelled_by_the_customer
    assert len(cancelled_by_the_timeout) == 1, cancelled_by_the_timeout

    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    stock_item = StockItem.objects.get(variant=variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (10, 0)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == replay_from_zero(
        stock_item
    )
    # The whole point: two cancellations, one release. A second one would hand the shop
    # two units of stock it never had.
    assert stock_item.movements.filter(kind=MovementKind.RELEASE).count() == 1
    # Exactly one of the two did the cancelling, and it is the one that says so. The
    # loser was refused by the optimistic lock if it read the order before the winner
    # committed and by the status check if it read it after; either way it changed
    # nothing, released nothing, and queued no second email about it.
    assert cancelled_by_the_customer[0] != (cancelled_by_the_timeout == [1]), (
        cancelled_by_the_customer,
        cancelled_by_the_timeout,
    )
    assert (
        OutboxMessage.objects.filter(
            task_name=ORDER_CANCELLATION_TASK, payload={"order_id": order.pk}
        ).count()
        == 1
    )


def test_the_timeout_is_on_the_beat_schedule() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["expire-pending-orders"]

    assert entry["task"] == expire_pending_orders.name
