"""Cancelling an order, and the one thing that must never happen twice when it is.

The reservation goes back to the shelf exactly once. Releasing it twice would add to
`quantity_available` a number the warehouse never held, which is stock invented out of
nothing and sold to the next customer who asks for it. Three ways in exist for that to
be attempted at the same moment -- the customer pressing the button twice, the customer
and the minute-by-minute timeout of task 3.2, the customer and the shop's own admin --
and each of them is tested here with real threads rather than by trusting the code.

What makes all three safe is one ordering, decided in task 3.2 and not revisited: the
status transition first, the stock after. ConcurrentTransitionMixin puts the status the
instance was read with into the WHERE clause of its UPDATE, so the loser of a race finds
nothing to update and stops there, having taken no stock lock and released nothing.
"""

import re
import threading
from decimal import Decimal

import pytest
from django.conf import settings
from django.core import mail
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from core.models import OutboxMessage
from core.money import Money
from inventory.models import MovementKind, StockItem, StockMovement
from inventory.tests.test_ledger import replay_from_zero
from inventory.tests.test_reservation import counters_of
from orders.models import Order, OrderStatus
from orders.services import (
    ORDER_CANCELLATION_TASK,
    REFUND_CANCELLED_ORDER_TASK,
    cancel_order,
    cancel_unpaid_order,
    release_expired_reservations,
)
from orders.tasks import send_order_cancellation
from orders.tests.test_expiry import an_order_holding_stock, releases_of
from promotions.models import DiscountRedemption
from promotions.services import preview_discount
from promotions.tests.factories import DiscountCodeFactory, DiscountRedemptionFactory
from users.tests.factories import UserFactory

LOCKED_VARIANT_ID = re.compile(r'"variant_id" = (\d+)')

pytestmark = pytest.mark.django_db

# Nothing here is about the timeout, so every order is placed just now and none of them
# is overdue. an_order_holding_stock backdates by default because its own module is.
JUST_PLACED = 0


def an_order(status: str = OrderStatus.PENDING, quantities: tuple[int, ...] = (2,)) -> Order:
    return an_order_holding_stock(
        status=status, placed_minutes_ago=JUST_PLACED, quantities=quantities
    )


def cancellations_queued_for(order: Order) -> int:
    return OutboxMessage.objects.filter(
        task_name=ORDER_CANCELLATION_TASK, payload={"order_id": order.pk}
    ).count()


def refunds_queued_for(order: Order) -> int:
    return OutboxMessage.objects.filter(
        task_name=REFUND_CANCELLED_ORDER_TASK, payload={"order_id": order.pk}
    ).count()


def run_together(*work: object) -> None:
    """Start every callable at one barrier and wait for all of them to come back.

    Each closes its own connection: a thread that leaves one open holds the rows it
    touched until the process ends, and the assertions after this call would then be
    reading through a lock nobody is going to release.
    """
    threads = [threading.Thread(target=job) for job in work]  # type: ignore[arg-type]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads), "a cancellation never finished"


def test_a_customer_cancels_their_unpaid_order_and_the_goods_go_back_on_sale() -> None:
    order = an_order()
    variant = order.items.get().variant

    assert cancel_unpaid_order(order.pk) is True

    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    stock_item = StockItem.objects.get(variant=variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (10, 0)
    assert stock_item.movements.filter(kind=MovementKind.RELEASE).get().quantity == 2


def test_a_cancellation_releases_each_line_by_exactly_what_that_line_reserved() -> None:
    # Three different quantities, so a release that took the wrong one cannot come out
    # even by accident, and the counters are checked against a replay of the ledger
    # rather than against themselves.
    order = an_order(quantities=(1, 4, 7))
    variants = [item.variant for item in order.items.select_related("variant")]

    assert cancel_unpaid_order(order.pk) is True

    assert counters_of(variants) == {variant.sku: (10, 0) for variant in variants}
    for variant in variants:
        stock_item = StockItem.objects.get(variant=variant)
        assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == replay_from_zero(
            stock_item
        )
    assert {
        movement.quantity for movement in StockMovement.objects.filter(kind=MovementKind.RELEASE)
    } == {1, 4, 7}


def test_the_shop_cancels_a_paid_order_and_asks_for_the_money_to_go_back() -> None:
    order = an_order(status=OrderStatus.PAID)
    variant = order.items.get().variant

    assert cancel_order(order.pk) is True

    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    stock_item = StockItem.objects.get(variant=variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (10, 0)
    # The refund is not made inside the cancelling transaction: it is written to the
    # outbox next to it, so that no gateway is called while this transaction holds the
    # order row and every stock row the order touches (ADR 0004, ADR 0006).
    assert refunds_queued_for(order) == 1
    assert cancellations_queued_for(order) == 1


def test_cancelling_an_order_nobody_paid_for_asks_for_no_refund() -> None:
    order = an_order()

    assert cancel_order(order.pk) is True

    assert refunds_queued_for(order) == 0
    assert cancellations_queued_for(order) == 1


def test_a_customer_cannot_cancel_an_order_that_has_already_been_paid() -> None:
    """Only the shop takes back money that has arrived, and it does so from the admin."""
    order = an_order(status=OrderStatus.PAID)
    variant = order.items.get().variant

    assert cancel_unpaid_order(order.pk) is False

    order.refresh_from_db()
    assert order.status == OrderStatus.PAID
    assert StockItem.objects.get(variant=variant).quantity_reserved == 2
    assert releases_of(order) == 0
    assert refunds_queued_for(order) == 0


@pytest.mark.parametrize("status", [OrderStatus.SHIPPED, OrderStatus.DELIVERED])
@pytest.mark.parametrize("cancel", [cancel_unpaid_order, cancel_order])
def test_an_order_that_has_left_the_warehouse_cannot_be_cancelled(
    status: str, cancel: object
) -> None:
    """ADR 0010, restated as a test: shipped is a source for no cancellation.

    Goods already on their way back are a return, with stock movements of their own and
    a refund of its own. Calling that a cancellation would erase the fact that something
    was shipped, and releasing the reservation here would put on the shelf a unit that
    has physically left the building.
    """
    order = an_order(status=status)
    variant = order.items.get().variant

    assert cancel(order.pk) is False  # type: ignore[operator]

    order.refresh_from_db()
    assert order.status == status
    assert StockItem.objects.get(variant=variant).quantity_reserved == 2
    assert releases_of(order) == 0
    assert cancellations_queued_for(order) == 0


def test_cancelling_an_order_a_second_time_releases_nothing_more() -> None:
    order = an_order()

    assert cancel_unpaid_order(order.pk) is True
    assert cancel_unpaid_order(order.pk) is False

    assert releases_of(order) == 1
    assert StockItem.objects.get(variant=order.items.get().variant).quantity_reserved == 0
    assert cancellations_queued_for(order) == 1


@pytest.mark.django_db(transaction=True)
def test_pressing_cancel_twice_at_once_releases_the_stock_only_once() -> None:
    """The double click, with two real requests in flight at the same instant.

    Both threads read a pending order and both intend to cancel it. Only one of the two
    UPDATEs finds a row still in `pending`; the other raises out of the state machine
    before it has asked the warehouse for anything.
    """
    order = an_order()
    variant = order.items.get().variant
    both_ready = threading.Barrier(2)
    outcomes: list[bool] = []

    def cancel_as_the_customer() -> None:
        try:
            both_ready.wait(timeout=30)
            outcomes.append(cancel_unpaid_order(order.pk))
        finally:
            connection.close()

    run_together(cancel_as_the_customer, cancel_as_the_customer)

    # Both came back with an answer rather than with an exception. Without this the
    # assertions below would also be satisfied by a second release that the ledger's own
    # check constraint killed on its way in: the transaction rolls back, the counters
    # come out right, and the only trace of the defect is a dead thread.
    assert len(outcomes) == 2, outcomes

    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    stock_item = StockItem.objects.get(variant=variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (10, 0)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == replay_from_zero(
        stock_item
    )
    # One transition, one release, one email queued. Two releases would be two units of
    # stock the shop never had.
    assert stock_item.movements.filter(kind=MovementKind.RELEASE).count() == 1
    assert sorted(outcomes) == [False, True]
    assert cancellations_queued_for(order) == 1


@pytest.mark.django_db(transaction=True)
def test_the_shop_and_the_customer_cancelling_at_once_release_the_stock_only_once() -> None:
    """An administrator working through the admin list while the customer gives up.

    The two callers permit different statuses and write different notes into the ledger,
    and that is the whole of their difference: both go through the same transaction, in
    the same lock order, so neither can be the one that releases a second time.
    """
    order = an_order()
    variant = order.items.get().variant
    both_ready = threading.Barrier(2)
    cancelled_by_the_shop: list[bool] = []
    cancelled_by_the_customer: list[bool] = []

    def cancel_from_the_admin() -> None:
        try:
            both_ready.wait(timeout=30)
            cancelled_by_the_shop.append(cancel_order(order.pk))
        finally:
            connection.close()

    def cancel_as_the_customer() -> None:
        try:
            both_ready.wait(timeout=30)
            cancelled_by_the_customer.append(cancel_unpaid_order(order.pk))
        finally:
            connection.close()

    run_together(cancel_from_the_admin, cancel_as_the_customer)

    assert len(cancelled_by_the_shop) == 1, cancelled_by_the_shop
    assert len(cancelled_by_the_customer) == 1, cancelled_by_the_customer

    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    stock_item = StockItem.objects.get(variant=variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (10, 0)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == replay_from_zero(
        stock_item
    )
    assert stock_item.movements.filter(kind=MovementKind.RELEASE).count() == 1
    assert cancelled_by_the_shop[0] != cancelled_by_the_customer[0]
    assert cancellations_queued_for(order) == 1


def test_the_order_row_is_updated_before_any_stock_row_is_locked() -> None:
    """The lock order, read out of the SQL, in one thread and thirty milliseconds.

    The three threaded tests above are what prove this matters; this is the cheap guard
    that fails the moment somebody moves the release above the transition. Both halves
    are asserted: the status UPDATE comes first and carries the old status in its WHERE
    clause, which is what makes the loser of a race lose, and the stock rows are then
    locked by ascending variant id, which is the one order every caller uses.
    """
    order = an_order(quantities=(1, 1, 1))
    variant_ids = sorted(item.variant_id for item in order.items.all())

    with CaptureQueriesContext(connection) as captured:
        assert cancel_unpaid_order(order.pk) is True

    statements = [query["sql"] for query in captured.captured_queries]
    status_update = next(
        position
        for position, sql in enumerate(statements)
        if sql.startswith('UPDATE "orders_order"') and "\"status\" = 'pending'" in sql
    )
    stock_locks = [
        (position, int(match.group(1)))
        for position, sql in enumerate(statements)
        if "FOR UPDATE" in sql and '"inventory_stockitem"' in sql
        for match in [LOCKED_VARIANT_ID.search(sql)]
        if match is not None
    ]
    assert stock_locks, statements
    assert status_update < stock_locks[0][0], statements
    assert [locked for _, locked in stock_locks] == variant_ids


def test_a_cancellation_queues_one_message_and_the_consumer_sends_one_email() -> None:
    order = an_order()

    assert cancel_unpaid_order(order.pk) is True

    message = OutboxMessage.objects.get(task_name=ORDER_CANCELLATION_TASK)
    assert message.payload == {"order_id": order.pk}
    # The dispatcher publishes, not the service (ADR 0004): the row exists the moment
    # the cancellation commits and nothing has reached the broker yet.
    assert message.published_at is None

    send_order_cancellation(str(message.id), order.pk)
    send_order_cancellation(str(message.id), order.pk)

    assert len(mail.outbox) == 1
    assert order.number in mail.outbox[0].subject
    assert mail.outbox[0].to == [order.contact_email]
    order.refresh_from_db()
    assert order.cancellation_email_sent_at is not None


def test_the_cancellation_email_is_written_in_the_language_of_the_order() -> None:
    order = an_order()
    Order.objects.filter(pk=order.pk).update(language="ru")
    assert cancel_unpaid_order(order.pk) is True

    # The worker has "en" active, the way it would after startup with no request ever
    # having run in this process. The email still comes out in Russian, because the task
    # reads order.language rather than translation.get_language().
    with translation.override("en"):
        send_order_cancellation("message", order.pk)

    assert "отменён" in mail.outbox[0].subject


def test_the_ledger_still_explains_the_counters_after_a_paid_order_is_cancelled() -> None:
    # The invariant of ADR 0003 asserted over the whole life of an order: received,
    # reserved at checkout, released on cancellation. A number that cannot be replayed
    # from its movements is a defect whatever it happens to be.
    order = an_order(status=OrderStatus.PAID, quantities=(3,))
    order.items.update(unit_price=Decimal("100.00"))

    assert cancel_order(order.pk) is True

    stock_item = StockItem.objects.get(variant=order.items.get().variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (10, 0)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == replay_from_zero(
        stock_item
    )
    assert [(movement.kind, movement.quantity) for movement in stock_item.movements.all()] == [
        (MovementKind.RECEIPT, 10),
        (MovementKind.RESERVATION, 3),
        (MovementKind.RELEASE, 3),
    ]


def test_cancelling_an_order_gives_its_discount_code_back() -> None:
    """The customer never received the goods, so the code was not spent. A campaign good
    for one order is good for one order again the moment that order stops existing.
    """
    order = an_order()
    code = DiscountCodeFactory.create(code="COMEBACK", usage_limit=1)
    DiscountRedemptionFactory.create(discount_code=code, order=order, customer=order.customer)

    assert cancel_unpaid_order(order.pk) is True

    redemption = DiscountRedemption.objects.get(order=order)
    assert redemption.released_at is not None
    assert preview_discount(
        code="COMEBACK",
        customer=UserFactory.create(),
        items_subtotal=Money(Decimal("1000.00"), settings.SHOP_CURRENCY),
    ) == Money(Decimal("100.00"), settings.SHOP_CURRENCY)


def test_the_shop_cancelling_a_paid_order_gives_the_discount_back_as_well() -> None:
    """Whatever the reason for the cancellation. A paid order that is called off sends
    the money back (ADR 0012) and the code with it -- neither is a thing the customer
    consumed.
    """
    order = an_order(status=OrderStatus.PAID)
    DiscountRedemptionFactory.create(order=order, customer=order.customer)

    assert cancel_order(order.pk) is True

    assert DiscountRedemption.objects.get(order=order).released_at is not None


def test_the_timeout_gives_back_the_discount_along_with_the_stock() -> None:
    order = an_order_holding_stock()
    DiscountRedemptionFactory.create(order=order, customer=order.customer)

    assert release_expired_reservations(timezone.now()) == 1

    assert DiscountRedemption.objects.get(order=order).released_at is not None


def test_a_cancellation_that_lost_the_race_gives_no_discount_back() -> None:
    """The loser of the optimistic lock on the status has changed nothing, and that has
    to include the code: a second release would hand the campaign a use it never spent.
    """
    order = an_order()
    DiscountRedemptionFactory.create(order=order, customer=order.customer)

    assert cancel_unpaid_order(order.pk) is True
    released_at = DiscountRedemption.objects.get(order=order).released_at

    assert cancel_unpaid_order(order.pk) is False

    assert DiscountRedemption.objects.get(order=order).released_at == released_at


def test_an_order_with_no_discount_cancels_exactly_as_it_did_before() -> None:
    order = an_order()

    assert cancel_unpaid_order(order.pk) is True
    assert not DiscountRedemption.objects.exists()
