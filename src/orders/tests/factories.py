from decimal import Decimal

from factory.declarations import LazyAttribute, SubFactory
from factory.django import DjangoModelFactory

from catalog.tests.factories import ProductVariantFactory
from orders.models import Order, OrderItem
from users.tests.factories import UserFactory


class OrderFactory(DjangoModelFactory[Order]):
    class Meta:
        model = Order

    customer = SubFactory(UserFactory)
    items_subtotal = Decimal("2450.00")
    shipping_cost = Decimal("70.00")
    shipping_method_name = "Carrier branch pickup point"
    discount_amount = Decimal("0.00")
    # Not a constant: the row-level check constraint refuses any order whose total does
    # not follow from the other three, so a factory that hardcoded it would break the
    # moment a test changed one of them.
    total_price = LazyAttribute(
        lambda order: order.items_subtotal + order.shipping_cost - order.discount_amount
    )
    contact_email = "taras@example.com"
    contact_phone = "+380501234567"
    recipient_name = "Taras Bondarenko"
    recipient_phone = "+380501234567"
    region = "Kyivska"
    city = "Kyiv"
    street = "Khreshchatyk"
    building = "22"
    apartment = "7"
    postal_code = "01001"


class OrderItemFactory(DjangoModelFactory[OrderItem]):
    class Meta:
        model = OrderItem

    order = SubFactory(OrderFactory)
    variant = SubFactory(ProductVariantFactory)
    quantity = 1
    # The factory copies the catalogue the way checkout will in stage 3, so that a test
    # renaming a product afterwards is asking the snapshot a real question.
    unit_price = LazyAttribute(lambda item: item.variant.price)
    product_name = LazyAttribute(lambda item: item.variant.product.name)
    variant_name = LazyAttribute(lambda item: item.variant.name)
    variant_sku = LazyAttribute(lambda item: item.variant.sku)
