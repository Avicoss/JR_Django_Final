"""Business operations over an order. Where the lifecycle decides, and stock obeys.

The dependency between this module and `inventory` runs one way only: an order reaches
for the warehouse, the warehouse never reaches back. `inventory.services` offers two
primitives over a set of lines -- reserve them, release them -- and knows nothing about
who is asking or why. Deciding that an unpaid order has run out of time, and that its
reservation is therefore to be given back, is a rule about the life of an order, so it
is written here. That is the same boundary ADR 0003 draws when it refuses a foreign key
from a stock movement to an order.
"""

from datetime import datetime

from django.db import transaction
from django_fsm import ConcurrentTransition

from inventory.services import release_reservation
from orders.models import Order, OrderStatus


def release_expired_reservations(placed_before: datetime) -> int:
    """Cancel orders left unpaid since `placed_before`, give their stock back, count them.

    An order nobody paid for holds goods no other customer can buy, so the shop takes
    the reservation back and lets the order go. Only pending orders are touched: a paid,
    shipped or delivered order is not an abandoned checkout, and a cancelled one has
    given its stock back already.
    """
    expired_order_ids = list(
        Order.objects.filter(status=OrderStatus.PENDING, created_at__lt=placed_before).values_list(
            "pk", flat=True
        )
    )
    cancelled_count = 0
    for order_id in expired_order_ids:
        if _cancel_and_release(order_id):
            cancelled_count += 1
    return cancelled_count


def _cancel_and_release(order_id: int) -> bool:
    """Cancel one order and release its lines, or report that somebody else got there first."""
    try:
        with transaction.atomic():
            order = Order.objects.get(pk=order_id)
            # Read inside the transaction rather than trusted from the query that
            # selected it: an order can be paid in between, and a paid order is not
            # an expired checkout.
            if order.status != OrderStatus.PENDING:
                return False
            # The status change goes first and the stock second, and that order is the
            # whole of the idempotency. ConcurrentTransitionMixin puts the status this
            # instance was read with into the WHERE clause of the update, so a second
            # canceller queues on this row, matches nothing once this one commits, and
            # raises below having released no stock at all. It is also one consistent
            # lock order -- the order row first, its stock rows after -- which is what
            # keeps a cancelling customer and this task off each other's deadlock.
            order.cancel()
            order.save(update_fields=["status", "updated_at"])
            release_reservation(
                [(item.variant, item.quantity) for item in order.items.select_related("variant")],
                note=f"reservation timed out, order {order.number}",
            )
    except ConcurrentTransition:
        # The customer cancelled it, or a payment landed, while this was running. Their
        # transition is the one that stands, and this one has changed nothing.
        return False
    return True
