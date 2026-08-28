from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from catalog.tests.factories import ProductVariantFactory
from core.money import Money
from orders.models import Order, OrderItem, generate_order_number
from orders.tests.factories import OrderFactory, OrderItemFactory
from users.models import Address
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def test_order_number_is_unique() -> None:
    order = OrderFactory.create()
    # The number is the order's name in every conversation with support, so it is also
    # what the object prints as.
    assert str(order) == order.number

    with pytest.raises(IntegrityError, match="number"), transaction.atomic():
        OrderFactory.create(number=order.number)


def test_generated_numbers_do_not_count_the_orders_placed_so_far() -> None:
    # A sequential number tells a competitor who orders twice how much the shop sold in
    # between, so consecutive orders must not produce consecutive numbers.
    numbers = {generate_order_number() for _ in range(200)}

    assert len(numbers) == 200
    assert all(len(number) == 11 and number[5] == "-" for number in numbers)
    assert not any(character in "ILOU" for number in numbers for character in number)


def test_total_price_that_does_not_follow_from_its_parts_is_refused() -> None:
    with (
        pytest.raises(IntegrityError, match="order_total_matches_its_parts"),
        transaction.atomic(),
    ):
        OrderFactory.create(
            items_subtotal=Decimal("1000.00"),
            shipping_cost=Decimal("70.00"),
            discount_amount=Decimal("100.00"),
            total_price=Decimal("970.01"),
        )


@pytest.mark.parametrize(
    ("field", "constraint"),
    [
        ("items_subtotal", "order_items_subtotal_not_negative"),
        ("shipping_cost", "order_shipping_cost_not_negative"),
        ("discount_amount", "order_discount_not_negative"),
    ],
)
def test_negative_money_on_an_order_is_refused(field: str, constraint: str) -> None:
    parts = {
        "items_subtotal": Decimal("100.00"),
        "shipping_cost": Decimal("50.00"),
        "discount_amount": Decimal("10.00"),
        field: Decimal("-1.00"),
    }
    total = parts["items_subtotal"] + parts["shipping_cost"] - parts["discount_amount"]

    with pytest.raises(IntegrityError, match=constraint), transaction.atomic():
        OrderFactory.create(total_price=total, **parts)


def test_a_negative_order_total_is_refused() -> None:
    # The arithmetic on its own would accept this: a discount larger than the goods and
    # the delivery together still adds up. The separate constraint is what refuses it.
    with (
        pytest.raises(IntegrityError, match="order_total_price_not_negative"),
        transaction.atomic(),
    ):
        OrderFactory.create(
            items_subtotal=Decimal("100.00"),
            shipping_cost=Decimal("0.00"),
            discount_amount=Decimal("150.00"),
            total_price=Decimal("-50.00"),
        )


@pytest.mark.parametrize("quantity", [0, -1])
def test_an_order_line_of_no_goods_is_refused(quantity: int) -> None:
    with (
        pytest.raises(IntegrityError, match="order_item_quantity_positive"),
        transaction.atomic(),
    ):
        OrderItemFactory.create(quantity=quantity)


def test_a_negative_unit_price_is_refused() -> None:
    with (
        pytest.raises(IntegrityError, match="order_item_unit_price_not_negative"),
        transaction.atomic(),
    ):
        OrderItemFactory.create(unit_price=Decimal("-1.00"))


def test_items_subtotal_equals_the_sum_of_the_lines() -> None:
    # The constraint on the order row cannot see the lines, so this is the half of the
    # money invariant that only a test can hold.
    order = OrderFactory.create(
        items_subtotal=Decimal("5350.00"),
        shipping_cost=Decimal("70.00"),
        discount_amount=Decimal("0.00"),
        total_price=Decimal("5420.00"),
    )
    OrderItemFactory.create(order=order, quantity=2, unit_price=Decimal("2450.00"))
    OrderItemFactory.create(order=order, quantity=1, unit_price=Decimal("450.00"))

    lines_total = sum(
        (line.line_total for line in order.items.all()), Money(Decimal("0.00"), order.currency)
    )

    assert lines_total == Money(order.items_subtotal, order.currency)


def test_a_line_total_is_derived_rather_than_stored() -> None:
    line = OrderItemFactory.create(quantity=3, unit_price=Decimal("199.99"))

    assert line.line_total == Money(Decimal("599.97"), "UAH")
    # A stored line total would be a third number able to disagree with the two it is
    # computed from, so no column may hold one.
    assert "line_total" not in {field.name for field in OrderItem._meta.get_fields()}


def test_a_variant_that_somebody_bought_cannot_be_deleted() -> None:
    line = OrderItemFactory.create()

    with pytest.raises(ProtectedError):
        line.variant.delete()

    assert OrderItem.objects.filter(pk=line.pk).exists()


def test_a_customer_with_orders_cannot_be_deleted() -> None:
    order = OrderFactory.create()

    with pytest.raises(ProtectedError):
        order.customer.delete()

    assert Order.objects.filter(pk=order.pk).exists()


def test_the_order_stays_readable_after_the_catalogue_changes_under_it() -> None:
    variant = ProductVariantFactory.create(
        sku="RD-3600-120", name="3.60 m, 120 g", price=Decimal("2450.00")
    )
    line = OrderItemFactory.create(variant=variant, quantity=1)
    order = line.order
    product_name_at_checkout = line.product_name

    variant.product.name = "Feeder rod, 2026 season"
    variant.product.save(update_fields=["name"])
    variant.name = "3.60 m, 140 g"
    variant.sku = "RD-3600-140"
    variant.price = Decimal("3100.00")
    variant.is_active = False
    variant.save()

    stored = OrderItem.objects.get(pk=line.pk)
    assert stored.product_name == product_name_at_checkout
    assert stored.product_name != variant.product.name
    assert stored.variant_name == "3.60 m, 120 g"
    assert stored.variant_sku == "RD-3600-120"
    assert stored.unit_price == Decimal("2450.00")
    assert stored.line_total == Money(Decimal("2450.00"), order.currency)
    assert str(stored) == "RD-3600-120 x 1"


def test_the_delivery_address_is_a_copy_and_not_a_link() -> None:
    customer = UserFactory.create(phone="+380501111111")
    order = OrderFactory.create(customer=customer, city="Lviv", street="Rynok", building="1")

    customer.phone = "+380509999999"
    customer.save(update_fields=["phone"])

    order.refresh_from_db()
    assert order.contact_phone == "+380501234567"
    assert (order.city, order.street, order.building) == ("Lviv", "Rynok", "1")
    # The copy is only a copy while nothing points back at the address book, so the
    # absence of that relation is part of the invariant, not a style choice.
    assert not any(
        field.is_relation and field.related_model is Address for field in Order._meta.get_fields()
    )
