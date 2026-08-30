"""The two ways stock gets onto the shelf: a delivery received and a shelf counted.

Both are admin actions on the variant change list rather than on either ledger page,
because a variant the warehouse has never held has no stock row and is therefore not on
those pages at all -- and a first delivery of a new SKU is exactly that case.

Everything here goes in through the admin, as a member of the Warehouse group, because
the guarantees being tested are guarantees about what a person can do: what the counters
become, what the ledger is left holding, and what the page says back. The service layer
underneath has its own tests in test_ledger.py and test_reservation.py.
"""

import threading
from typing import TYPE_CHECKING

import pytest
from django.contrib.auth.models import Group
from django.db import connection, transaction
from django.test import Client

from catalog.models import ProductVariant
from catalog.tests.factories import ProductVariantFactory
from inventory.models import MovementKind, StockItem, StockMovement
from inventory.services import record_movement
from inventory.tests.test_ledger import replay_from_zero, wait_for_a_session_blocked_on_a_lock
from users.models import User
from users.tests.factories import UserFactory

if TYPE_CHECKING:
    # Exists only in django-stubs: what Client.post is declared to answer with, which is
    # an HttpResponse plus the context the templates were rendered against.
    from django.test.client import _MonkeyPatchedWSGIResponse as AdminResponse

pytestmark = pytest.mark.django_db

VARIANT_LIST_URL = "/admin/catalog/productvariant/"
RECEIVE_ACTION = "receive_stock_for_selected_variants"
STOCKTAKE_ACTION = "record_stocktake_for_selected_variants"


def a_warehouse_client() -> Client:
    member: User = UserFactory.create(is_staff=True)
    member.groups.add(Group.objects.get(name="Warehouse"))
    client = Client()
    client.force_login(member)
    return client


def a_variant_holding(quantity_on_hand: int, reserved: int = 0) -> ProductVariant:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, quantity_on_hand, note="opening balance")
    if reserved:
        record_movement(variant, MovementKind.RESERVATION, reserved, note="an open order")
    return variant


def counters_of(variant: ProductVariant) -> tuple[int, int]:
    stock_item = StockItem.objects.get(variant=variant)
    return stock_item.quantity_on_hand, stock_item.quantity_reserved


def movements_of(variant: ProductVariant) -> list[tuple[str, int]]:
    return list(
        StockMovement.objects.filter(stock_item__variant=variant).values_list("kind", "quantity")
    )


def messages_of(response: "AdminResponse") -> list[str]:
    return [str(message) for message in response.context["messages"]]


def receive(
    client: Client, variants: list[ProductVariant], quantity: int, note: str = ""
) -> "AdminResponse":
    return _post(client, RECEIVE_ACTION, variants, {"quantity": str(quantity), "note": note})


def count(
    client: Client, variants: list[ProductVariant], counted: int, note: str = ""
) -> "AdminResponse":
    return _post(
        client, STOCKTAKE_ACTION, variants, {"counted_quantity": str(counted), "note": note}
    )


def _post(
    client: Client, action: str, variants: list[ProductVariant], answers: dict[str, str]
) -> "AdminResponse":
    """The second POST of the action: the selection, plus what the form asked for.

    "apply" is the submit button on the intermediate page and is what tells this POST
    apart from the click that opened the form. The language is pinned because the
    assertions read the messages back (conventions, section 10).
    """
    return client.post(
        VARIANT_LIST_URL,
        {
            "action": action,
            "_selected_action": [str(variant.pk) for variant in variants],
            "apply": "1",
            **answers,
        },
        headers={"accept-language": "en"},
        follow=True,
    )


def test_the_action_asks_for_a_quantity_before_it_records_anything() -> None:
    """The intermediate page, and the selection it has to carry back into the next POST.

    Nothing is written by the click that opens it: the form is what turns a selection
    into a movement, and until it comes back the ledger has not been touched.
    """
    variant = a_variant_holding(4)

    asked = a_warehouse_client().post(
        VARIANT_LIST_URL,
        {"action": RECEIVE_ACTION, "_selected_action": [str(variant.pk)]},
        headers={"accept-language": "en"},
    )

    page = asked.content.decode()
    assert asked.status_code == 200
    assert 'name="quantity"' in page
    assert f'name="_selected_action" value="{variant.pk}"' in page
    assert f'name="action" value="{RECEIVE_ACTION}"' in page
    assert movements_of(variant) == [("receipt", 4)]


def test_a_quantity_the_form_refuses_sends_the_page_back_and_records_nothing() -> None:
    variant = a_variant_holding(4)

    answered = receive(a_warehouse_client(), [variant], 0)

    assert answered.status_code == 200
    assert 'name="quantity"' in answered.content.decode()
    assert counters_of(variant) == (4, 0)


def test_a_receipt_moves_the_counters_by_exactly_what_arrived() -> None:
    variant = a_variant_holding(4)

    applied = receive(a_warehouse_client(), [variant], 6, note="delivery note 118")

    assert counters_of(variant) == (10, 0)
    assert movements_of(variant) == [("receipt", 4), ("receipt", 6)]
    assert StockMovement.objects.get(kind=MovementKind.RECEIPT, quantity=6).note == (
        "delivery note 118"
    )
    assert messages_of(applied) == ["Stock updated for 1 variant."]


def test_a_variant_the_warehouse_has_never_held_can_be_received_for_the_first_time() -> None:
    """Why both actions live on the variant list rather than on the stock item list: a
    variant with no movements has no StockItem row, so it is on no page the ledger draws.
    """
    variant = ProductVariantFactory.create()
    assert not StockItem.objects.filter(variant=variant).exists()

    receive(a_warehouse_client(), [variant], 12)

    assert counters_of(variant) == (12, 0)


def test_one_receipt_covers_every_variant_that_was_selected() -> None:
    first = a_variant_holding(1)
    second = a_variant_holding(2)

    applied = receive(a_warehouse_client(), [first, second], 5)

    assert counters_of(first) == (6, 0)
    assert counters_of(second) == (7, 0)
    assert messages_of(applied) == ["Stock updated for 2 variants."]


def test_the_stocktake_action_asks_for_the_counted_quantity_first() -> None:
    """The other intermediate page, and the sentence on it that says what the action
    does with the number: the count is the question, the difference is what is written.
    """
    variant = a_variant_holding(4)

    asked = a_warehouse_client().post(
        VARIANT_LIST_URL,
        {"action": STOCKTAKE_ACTION, "_selected_action": [str(variant.pk)]},
        headers={"accept-language": "en"},
    )

    page = asked.content.decode()
    assert asked.status_code == 200
    assert 'name="counted_quantity"' in page
    assert "the difference against the ledger, never the count itself" in page
    assert movements_of(variant) == [("receipt", 4)]


def test_a_count_above_what_the_ledger_believed_records_the_surplus() -> None:
    variant = a_variant_holding(4)

    count(a_warehouse_client(), [variant], 7, note="quarterly count")

    assert counters_of(variant) == (7, 0)
    assert movements_of(variant) == [("receipt", 4), ("stocktake_surplus", 3)]


def test_a_count_below_what_the_ledger_believed_records_the_shortage() -> None:
    variant = a_variant_holding(9)

    count(a_warehouse_client(), [variant], 2)

    assert counters_of(variant) == (2, 0)
    assert movements_of(variant) == [("receipt", 9), ("stocktake_shortage", 7)]


def test_a_count_that_agrees_with_the_ledger_records_no_movement_at_all() -> None:
    """Zero is not a legal movement quantity, and there is nothing to explain: the shelf
    and the ledger already say the same thing, so the honest ledger entry is none.
    """
    variant = a_variant_holding(5)

    applied = count(a_warehouse_client(), [variant], 5)

    assert counters_of(variant) == (5, 0)
    assert movements_of(variant) == [("receipt", 5)]
    assert messages_of(applied) == [
        "Stock updated for 0 variants.",
        "1 variant was already at that level, so nothing was recorded.",
    ]


def test_a_count_below_what_open_orders_hold_is_refused_and_names_the_sku() -> None:
    """The constraint's own case, from the warehouse's end (ADR 0003): the shop has
    promised four and the shelf has two, and the answer is a sentence somebody can act
    on rather than a 500 or a row quietly skipped. Nothing about the variant moves --
    the reservations come off first, and the shop learns what it cannot ship today.
    """
    variant = a_variant_holding(5, reserved=4)

    refused = count(a_warehouse_client(), [variant], 2)

    assert counters_of(variant) == (5, 4)
    assert movements_of(variant) == [("receipt", 5), ("reservation", 4)]
    assert messages_of(refused) == [
        "Stock updated for 0 variants.",
        f"{variant.sku} was left alone: 2 counted, but 4 are already reserved for open "
        "orders. Release those reservations first.",
    ]


def test_a_row_the_ledger_refuses_leaves_every_other_row_in_the_batch_applied() -> None:
    """The reason each row is applied in a transaction of its own, and the invariant a
    refactor that hoists one atomic() over the loop would break.

    Deliberately the opposite of reserve_stock, which reserves a whole cart or none of
    it: a checkout holding half a cart has sold goods it cannot deliver, while a count
    of twenty shelves with one line the ledger refuses is nineteen shelves whose numbers
    are now right.
    """
    counted_first = a_variant_holding(8)
    promised = a_variant_holding(5, reserved=4)
    counted_last = a_variant_holding(8)

    refused = count(a_warehouse_client(), [counted_first, promised, counted_last], 2)

    assert counters_of(counted_first) == (2, 0)
    assert counters_of(counted_last) == (2, 0)
    assert counters_of(promised) == (5, 4)
    assert movements_of(promised) == [("receipt", 5), ("reservation", 4)]
    assert messages_of(refused)[0] == "Stock updated for 2 variants."
    assert promised.sku in messages_of(refused)[1]


@pytest.mark.django_db(transaction=True)
def test_two_receipts_of_the_same_variant_at_the_same_time_both_land() -> None:
    """Two people booking in deliveries of one SKU at the same moment, and the lock that
    makes the second one wait.

    Each selected row is one record_movement call and nothing wraps the loop, so this is
    what two of those look like when they overlap. The first transaction holds the stock
    row open, the second is proved to be queued behind it through pg_stat_activity rather
    than merely assumed to be, and then both are let go. Take select_for_update out of
    record_movement and the second still queues -- its own UPDATE would need the row --
    but it queues having already read a level the first is about to change, so it writes
    ten plus four where seventeen is the truth, and the assertion on the counter is what
    catches that.
    """
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 10, note="opening balance")

    holding_the_row = threading.Event()
    may_finish = threading.Event()
    outcome: dict[str, BaseException | None] = {}

    def receive_a_delivery(contender: str, quantity: int, take_the_row_first: bool) -> None:
        try:
            with transaction.atomic():
                if take_the_row_first:
                    StockItem.objects.select_for_update().get(variant=variant)
                    holding_the_row.set()
                    may_finish.wait(timeout=10)
                record_movement(variant, MovementKind.RECEIPT, quantity, note=contender)
            outcome[contender] = None
        # Broad on purpose and only here: the thread has to hand whatever went wrong
        # back to the assertions below, which are where a human sees it.
        except Exception as failure:
            outcome[contender] = failure
        finally:
            connection.close()

    first = threading.Thread(target=receive_a_delivery, args=("first", 3, True))
    first.start()
    assert holding_the_row.wait(timeout=10)

    second = threading.Thread(target=receive_a_delivery, args=("second", 4, False))
    second.start()
    assert wait_for_a_session_blocked_on_a_lock(), "the second receipt never queued"

    may_finish.set()
    first.join(timeout=10)
    second.join(timeout=10)

    assert outcome["first"] is None, outcome["first"]
    assert outcome["second"] is None, outcome["second"]
    stock_item = StockItem.objects.get(variant=variant)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == (17, 0)
    assert (stock_item.quantity_on_hand, stock_item.quantity_reserved) == replay_from_zero(
        stock_item
    )
    assert stock_item.movements.count() == 3
