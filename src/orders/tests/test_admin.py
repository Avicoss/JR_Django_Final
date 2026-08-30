"""The admin action a member of staff actually presses, driven through the admin itself.

The service underneath is tested in test_cancellation.py. What is tested here is the
path from the change list to it: that the action is offered, that it releases the stock
and asks for the money back, that it says how many orders it moved and how many it left
alone, and that nothing on this page can rewrite an order's money or its status by hand.
"""

import pytest
from django.test import Client

from core.models import OutboxMessage
from inventory.models import MovementKind, StockItem
from orders.models import Order, OrderStatus
from orders.services import ORDER_CANCELLATION_TASK, REFUND_CANCELLED_ORDER_TASK
from orders.tests.test_cancellation import an_order
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

ORDER_LIST_URL = "/admin/orders/order/"


def an_administrator() -> Client:
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(staff)
    return client


def cancel_from_the_admin(client: Client, *orders: Order) -> object:
    return client.post(
        ORDER_LIST_URL,
        {
            "action": "cancel_selected_orders",
            "_selected_action": [str(order.pk) for order in orders],
            "index": "0",
        },
        follow=True,
        # The admin is not language-prefixed, so the language it renders in is the one
        # asked for here. Without that this asserts against whatever LANGUAGE_CODE says.
        headers={"accept-language": "en"},
    )


def test_the_action_cancels_a_paid_order_releases_its_stock_and_asks_for_a_refund() -> None:
    order = an_order(status=OrderStatus.PAID)
    variant = order.items.get().variant

    page = cancel_from_the_admin(an_administrator(), order)

    order.refresh_from_db()
    assert order.status == OrderStatus.CANCELLED
    stock_item = StockItem.objects.get(variant=variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (10, 0)
    assert stock_item.movements.filter(kind=MovementKind.RELEASE).get().quantity == 2
    assert OutboxMessage.objects.filter(task_name=REFUND_CANCELLED_ORDER_TASK).count() == 1
    assert OutboxMessage.objects.filter(task_name=ORDER_CANCELLATION_TASK).count() == 1
    assert "1 order cancelled." in page.content.decode()  # type: ignore[attr-defined]


def test_the_action_says_which_of_the_selected_orders_it_could_not_touch() -> None:
    """A selection is made against a page that was drawn some time ago.

    Between the two, an order can ship or be cancelled by its customer. Reporting the
    count rather than failing the whole action is what lets an administrator select a
    screenful without checking each row first.
    """
    cancellable = an_order()
    shipped = an_order(status=OrderStatus.SHIPPED)

    page = cancel_from_the_admin(an_administrator(), cancellable, shipped).content.decode()  # type: ignore[attr-defined]

    cancellable.refresh_from_db()
    shipped.refresh_from_db()
    assert cancellable.status == OrderStatus.CANCELLED
    assert shipped.status == OrderStatus.SHIPPED
    assert "1 order cancelled." in page
    assert "1 order was left alone" in page


def test_an_order_cannot_be_typed_in_or_deleted_from_the_admin() -> None:
    # An order added here would hold no stock reservation, and a deleted one would take
    # the shop's own record of a sale with it.
    order = an_order()
    client = an_administrator()

    assert client.get(f"{ORDER_LIST_URL}add/").status_code == 403
    assert client.post(f"{ORDER_LIST_URL}{order.pk}/delete/").status_code == 403


def advance_from_the_admin(client: Client, action: str, *orders: Order) -> object:
    return client.post(
        ORDER_LIST_URL,
        {
            "action": action,
            "_selected_action": [str(order.pk) for order in orders],
            "index": "0",
        },
        follow=True,
        headers={"accept-language": "en"},
    )


def test_the_shipped_action_moves_a_paid_order_and_nothing_else() -> None:
    paid = an_order(status=OrderStatus.PAID)
    pending = an_order(status=OrderStatus.PENDING)

    page = advance_from_the_admin(
        an_administrator(), "mark_selected_orders_shipped", paid, pending
    ).content.decode()  # type: ignore[attr-defined]

    paid.refresh_from_db()
    pending.refresh_from_db()
    assert paid.status == OrderStatus.SHIPPED
    assert pending.status == OrderStatus.PENDING
    assert "1 order updated." in page
    assert "1 order was left alone" in page


def test_the_delivered_action_moves_a_shipped_order_and_nothing_else() -> None:
    shipped = an_order(status=OrderStatus.SHIPPED)
    paid = an_order(status=OrderStatus.PAID)

    page = advance_from_the_admin(
        an_administrator(), "mark_selected_orders_delivered", shipped, paid
    ).content.decode()  # type: ignore[attr-defined]

    shipped.refresh_from_db()
    paid.refresh_from_db()
    assert shipped.status == OrderStatus.DELIVERED
    assert paid.status == OrderStatus.PAID
    assert "1 order updated." in page
    assert "1 order was left alone" in page


@pytest.mark.parametrize(
    ("action", "forbidden_status"),
    [
        ("mark_selected_orders_shipped", OrderStatus.PENDING),
        ("mark_selected_orders_shipped", OrderStatus.SHIPPED),
        ("mark_selected_orders_shipped", OrderStatus.DELIVERED),
        ("mark_selected_orders_shipped", OrderStatus.CANCELLED),
        ("mark_selected_orders_delivered", OrderStatus.PENDING),
        ("mark_selected_orders_delivered", OrderStatus.PAID),
        ("mark_selected_orders_delivered", OrderStatus.DELIVERED),
        ("mark_selected_orders_delivered", OrderStatus.CANCELLED),
    ],
)
def test_neither_action_moves_an_order_it_does_not_start_from(
    action: str, forbidden_status: str
) -> None:
    order = an_order(status=forbidden_status)

    advance_from_the_admin(an_administrator(), action, order)

    order.refresh_from_db()
    assert order.status == forbidden_status


def test_the_change_form_offers_no_way_to_rewrite_the_status_or_the_money() -> None:
    """The status field is protected (ADR 0010) and the money is a record of the past.

    A dropdown over the status would not merely be wrong policy: assigning to a
    protected FSMField raises, so the page would break rather than misbehave.
    """
    order = an_order()

    page = an_administrator().get(f"{ORDER_LIST_URL}{order.pk}/change/")

    editable = set(page.context["adminform"].form.fields)
    assert not editable & {"status", "total_price", "items_subtotal", "number", "customer"}
    # The delivery address stays writable: correcting a mistyped street before the parcel
    # leaves is ordinary work.
    assert "street" in editable
