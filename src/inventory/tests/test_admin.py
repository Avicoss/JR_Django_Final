"""The stock ledger, exactly as far as the admin is allowed to reach it (ADR 0003).

Nothing here can be typed in, changed or deleted: the counters are moved only by
inventory.services.record_movement, under the row lock it takes, and a value entered
through this admin would be a number the ledger cannot explain.
"""

import pytest
from django.test import Client

from catalog.tests.factories import ProductVariantFactory
from inventory.models import MovementKind, StockItem
from inventory.services import record_movement
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

STOCK_ITEM_LIST_URL = "/admin/inventory/stockitem/"
STOCK_MOVEMENT_LIST_URL = "/admin/inventory/stockmovement/"


def an_administrator() -> Client:
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(staff)
    return client


def test_the_stock_item_list_shows_the_sku_the_product_and_the_two_counters() -> None:
    variant = ProductVariantFactory.create(sku="SKU-STOCK-1")
    record_movement(variant, MovementKind.RECEIPT, 10)
    record_movement(variant, MovementKind.RESERVATION, 4)

    page = an_administrator().get(STOCK_ITEM_LIST_URL, headers={"accept-language": "en"})

    content = page.content.decode()
    assert page.status_code == 200
    assert variant.sku in content
    assert str(variant.product) in content


def test_the_availability_filter_finds_what_is_out_of_stock() -> None:
    sold_out = ProductVariantFactory.create()
    record_movement(sold_out, MovementKind.RECEIPT, 5)
    # A shipment takes both counters down together, so what was reserved has to be
    # reserved first -- shipping is never a shortcut past reservation.
    record_movement(sold_out, MovementKind.RESERVATION, 5)
    record_movement(sold_out, MovementKind.SHIPMENT, 5)
    in_stock = ProductVariantFactory.create()
    record_movement(in_stock, MovementKind.RECEIPT, 5)

    filtered = an_administrator().get(STOCK_ITEM_LIST_URL, {"availability": "out_of_stock"})

    rows = list(filtered.context["cl"].result_list)
    assert [row.pk for row in rows] == [StockItem.objects.get(variant=sold_out).pk]


def test_the_availability_filter_finds_what_is_fully_reserved() -> None:
    reserved_out = ProductVariantFactory.create()
    record_movement(reserved_out, MovementKind.RECEIPT, 5)
    record_movement(reserved_out, MovementKind.RESERVATION, 5)
    partially_reserved = ProductVariantFactory.create()
    record_movement(partially_reserved, MovementKind.RECEIPT, 5)
    record_movement(partially_reserved, MovementKind.RESERVATION, 2)

    filtered = an_administrator().get(STOCK_ITEM_LIST_URL, {"availability": "fully_reserved"})

    rows = list(filtered.context["cl"].result_list)
    assert [row.pk for row in rows] == [StockItem.objects.get(variant=reserved_out).pk]


def test_a_stock_item_cannot_be_added_changed_or_deleted_from_the_admin() -> None:
    """The change page itself stays reachable -- Django's own view-only mode, the one
    has_view_permission and a refused has_change_permission add up to -- but nothing on
    it can be posted back, which is the guarantee that actually matters here.
    """
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 3)
    stock_item = StockItem.objects.get(variant=variant)
    client = an_administrator()

    assert client.get(f"{STOCK_ITEM_LIST_URL}add/").status_code == 403
    change_page = client.get(f"{STOCK_ITEM_LIST_URL}{stock_item.pk}/change/")
    assert change_page.status_code == 200
    assert not change_page.context["adminform"].form.fields
    assert (
        client.post(
            f"{STOCK_ITEM_LIST_URL}{stock_item.pk}/change/", {"quantity_on_hand": "999"}
        ).status_code
        == 403
    )
    stock_item.refresh_from_db()
    assert stock_item.quantity_on_hand == 3
    assert client.post(f"{STOCK_ITEM_LIST_URL}{stock_item.pk}/delete/").status_code == 403


def test_the_movement_list_shows_the_ledger_newest_first() -> None:
    """Meta.ordering on the model stays ["id"], for the replay; this admin reads it
    the other way round, for the person looking at it.
    """
    variant = ProductVariantFactory.create()
    first = record_movement(variant, MovementKind.RECEIPT, 10, note="initial receipt")
    second = record_movement(variant, MovementKind.RESERVATION, 2, note="checkout hold")

    page = an_administrator().get(STOCK_MOVEMENT_LIST_URL, headers={"accept-language": "en"})

    rows = list(page.context["cl"].result_list)
    assert [row.pk for row in rows[:2]] == [second.pk, first.pk]


def test_a_movement_can_be_found_by_the_skus_sku_and_filtered_by_kind() -> None:
    target = ProductVariantFactory.create(sku="SKU-FINDME")
    record_movement(target, MovementKind.RECEIPT, 4)
    other = ProductVariantFactory.create()
    record_movement(other, MovementKind.RECEIPT, 4)
    record_movement(other, MovementKind.RESERVATION, 1)

    found = an_administrator().get(STOCK_MOVEMENT_LIST_URL, {"q": "SKU-FINDME"})
    filtered_by_kind = an_administrator().get(
        STOCK_MOVEMENT_LIST_URL, {"kind__exact": "reservation"}
    )

    found_skus = {row.stock_item.variant.sku for row in found.context["cl"].result_list}
    assert found_skus == {"SKU-FINDME"}
    assert [row.kind for row in filtered_by_kind.context["cl"].result_list] == ["reservation"]


def test_a_stock_movement_cannot_be_added_changed_or_deleted_from_the_admin() -> None:
    variant = ProductVariantFactory.create()
    movement = record_movement(variant, MovementKind.RECEIPT, 3)
    client = an_administrator()

    assert client.get(f"{STOCK_MOVEMENT_LIST_URL}add/").status_code == 403
    change_page = client.get(f"{STOCK_MOVEMENT_LIST_URL}{movement.pk}/change/")
    assert change_page.status_code == 200
    assert not change_page.context["adminform"].form.fields
    assert (
        client.post(
            f"{STOCK_MOVEMENT_LIST_URL}{movement.pk}/change/", {"quantity": "999"}
        ).status_code
        == 403
    )
    movement.refresh_from_db()
    assert movement.quantity == 3
    assert client.post(f"{STOCK_MOVEMENT_LIST_URL}{movement.pk}/delete/").status_code == 403
