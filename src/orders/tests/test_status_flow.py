from collections.abc import Callable

import pytest
from django.db import transaction
from django_fsm import ConcurrentTransition, TransitionNotAllowed

from orders.models import Order, OrderStatus
from orders.tests.factories import OrderFactory

pytestmark = pytest.mark.django_db


def _transitions_of(order: Order) -> dict[str, Callable[[], None]]:
    return {
        OrderStatus.PAID: order.mark_paid,
        OrderStatus.SHIPPED: order.mark_shipped,
        OrderStatus.DELIVERED: order.mark_delivered,
        OrderStatus.CANCELLED: order.cancel,
    }


ALLOWED = [
    (OrderStatus.PENDING, OrderStatus.PAID),
    (OrderStatus.PENDING, OrderStatus.CANCELLED),
    (OrderStatus.PAID, OrderStatus.SHIPPED),
    (OrderStatus.PAID, OrderStatus.CANCELLED),
    (OrderStatus.SHIPPED, OrderStatus.DELIVERED),
]

# Everything the state machine is not allowed to do, written out rather than derived
# from the model, so that widening a source list in models.py cannot quietly widen the
# test with it.
FORBIDDEN = [
    (OrderStatus.PENDING, OrderStatus.SHIPPED),
    (OrderStatus.PENDING, OrderStatus.DELIVERED),
    (OrderStatus.PAID, OrderStatus.DELIVERED),
    # A shipped order is returned, not cancelled. That is a different process.
    (OrderStatus.SHIPPED, OrderStatus.CANCELLED),
    (OrderStatus.SHIPPED, OrderStatus.PAID),
    (OrderStatus.DELIVERED, OrderStatus.PAID),
    (OrderStatus.DELIVERED, OrderStatus.SHIPPED),
    (OrderStatus.DELIVERED, OrderStatus.CANCELLED),
    (OrderStatus.CANCELLED, OrderStatus.PAID),
    (OrderStatus.CANCELLED, OrderStatus.SHIPPED),
    (OrderStatus.CANCELLED, OrderStatus.DELIVERED),
]


@pytest.mark.parametrize(("source", "target"), ALLOWED)
def test_allowed_transition_moves_the_order_and_survives_reload(source: str, target: str) -> None:
    order = OrderFactory.create(status=source)

    _transitions_of(order)[target]()
    order.save(update_fields=["status", "updated_at"])

    order.refresh_from_db()
    assert order.status == target


@pytest.mark.parametrize(("source", "target"), FORBIDDEN)
def test_forbidden_transition_is_refused(source: str, target: str) -> None:
    order = OrderFactory.create(status=source)

    with pytest.raises(TransitionNotAllowed):
        _transitions_of(order)[target]()

    assert order.status == source


def test_status_cannot_be_assigned_around_the_state_machine() -> None:
    order = OrderFactory.create()

    with pytest.raises(AttributeError):
        order.status = OrderStatus.PAID

    order.refresh_from_db()
    assert order.status == OrderStatus.PENDING


def test_a_new_order_starts_pending() -> None:
    assert OrderFactory.create().status == OrderStatus.PENDING


def test_a_sequential_transition_still_saves() -> None:
    order = OrderFactory.create()

    order.mark_paid()
    order.save(update_fields=["status", "updated_at"])
    order.mark_shipped()
    order.save(update_fields=["status", "updated_at"])

    order.refresh_from_db()
    assert order.status == OrderStatus.SHIPPED


def test_a_transition_from_a_state_someone_else_has_left_is_refused() -> None:
    # Outbox delivery is at-least-once (ADR 0004), so the payment provider's webhook
    # arrives twice as a matter of course. Two objects, not one reused: the second must
    # carry the status it read before the first save, which is what a second worker
    # holding its own copy of the order actually has.
    placed = OrderFactory.create()
    first = Order.objects.get(pk=placed.pk)
    second = Order.objects.get(pk=placed.pk)

    first.mark_paid()
    first.save(update_fields=["status", "updated_at"])

    # The refusal breaks the transaction it is raised in, which is the point: the
    # caller is meant to run the transition inside transaction.atomic() so that the
    # whole attempt, side effects included, is rolled back with it.
    with pytest.raises(ConcurrentTransition), transaction.atomic():
        second.mark_paid()
        second.save(update_fields=["status", "updated_at"])

    placed.refresh_from_db()
    assert placed.status == OrderStatus.PAID
    assert Order.objects.filter(pk=placed.pk, status=OrderStatus.PAID).count() == 1
