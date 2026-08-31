"""What POST /api/orders/ accepts, and what every other verb on it gives back.

OrderCreateSerializer takes exactly what orders.services.place_order's DeliveryDetails
needs, plus the delivery method code and the optional discount code -- the same fields
orders.forms.CheckoutForm collects from a browser. DELIVERY_FIELDS is imported rather
than restated, so the two lists cannot drift apart, and building it as a ModelSerializer
over Order gives every field the length and the type the column it is copied into has.

OrderListSerializer and OrderDetailSerializer are the customer's own read of an order,
named field by field rather than `fields = "__all__"`: idempotency_key, country and the
three *_sent_at columns are bookkeeping an order's owner has no reason to read, and a
serializer that names every field it exposes cannot leak the next one added to the model
by accident.
"""

from rest_framework import serializers

from orders.forms import DELIVERY_FIELDS
from orders.models import Order, OrderItem, OrderStatus
from orders.services import DeliveryDetails


class OrderCreateSerializer(serializers.ModelSerializer[Order]):
    # A bare code, not a ChoiceField built from the active shipping driver's methods:
    # orders.services.place_order already validates it against the driver and raises
    # UnknownShippingMethod for one it does not recognise, and duplicating that choice
    # list here would be a second place for "which methods exist" to go stale against
    # ADR 0006's Nova Poshta driver when it lands.
    shipping_method = serializers.CharField()
    # Optional, and validated by nobody here for the reason the form gives at greater
    # length: whether a code exists, is open, has uses left and covers this cart is one
    # question with seven answers, and the only place that can answer it is inside the
    # transaction that places the order, under the code's row lock.
    discount_code = serializers.CharField(
        required=False, allow_blank=True, max_length=32, default=""
    )

    class Meta:
        model = Order
        fields = [*DELIVERY_FIELDS, "shipping_method", "discount_code"]

    def delivery_details(self) -> DeliveryDetails:
        """The validated answers as the value object orders.services.place_order takes."""
        return DeliveryDetails(**{name: self.validated_data[name] for name in DELIVERY_FIELDS})


class OrderItemSerializer(serializers.ModelSerializer[OrderItem]):
    class Meta:
        model = OrderItem
        fields = ["variant_sku", "product_name", "variant_name", "quantity", "unit_price"]
        read_only_fields = fields


class OrderListSerializer(serializers.ModelSerializer[Order]):
    """One row of GET /api/orders/, the account's order history as JSON."""

    status = serializers.ChoiceField(choices=OrderStatus.choices, read_only=True)
    # Annotated by orders.selectors.list_customer_orders, not a model field.
    item_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Order
        fields = ["number", "status", "created_at", "total_price", "item_count"]
        read_only_fields = fields


class OrderDetailSerializer(serializers.ModelSerializer[Order]):
    """GET /api/orders/<number>/: everything the order page prints about one order."""

    status = serializers.ChoiceField(choices=OrderStatus.choices, read_only=True)
    items = OrderItemSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = [
            "number",
            "status",
            "created_at",
            "items_subtotal",
            "shipping_cost",
            "shipping_method_name",
            "discount_amount",
            "total_price",
            "currency",
            "contact_email",
            "contact_phone",
            "recipient_name",
            "recipient_phone",
            "region",
            "city",
            "street",
            "building",
            "apartment",
            "postal_code",
            "items",
        ]
        read_only_fields = fields
