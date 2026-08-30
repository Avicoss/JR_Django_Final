"""What POST and PATCH /api/cart/ carry, and the shape GET, POST, PATCH and DELETE
answer with -- a cart's contents, whichever of them changed it.

Which cart is being read or changed never comes from here: cart.services resolves it
from the authenticated request alone (see cart.api.views). CartQuantitySerializer names
a variant by SKU and a quantity, exactly what cart.forms.CartQuantityForm asks a
browser for, and nothing that could point at somebody else's line. Removing one line is
not a body a serializer validates at all any more -- DELETE /api/cart/items/<sku>/ takes
the SKU from the address itself.
"""

from rest_framework import serializers

from cart.selectors import CartContents, CartLine
from catalog.models import ProductVariant


class CartQuantitySerializer(serializers.Serializer[ProductVariant]):
    """The variant a cart operation adds or sets a quantity for, named by SKU.

    Inactive variants are accepted on purpose, the same reason
    cart.forms.CartLineForm gives: a line can be sitting in the cart because its
    variant was withdrawn after it was added, and cart.services decides separately
    whether it may be added to or increased.
    """

    sku: "serializers.SlugRelatedField[ProductVariant]" = serializers.SlugRelatedField(
        slug_field="sku", queryset=ProductVariant.objects.select_related("product")
    )
    quantity = serializers.IntegerField(min_value=1)


class CartItemOutputSerializer(serializers.Serializer[CartLine]):
    """One line of the cart, exactly what cart.selectors.CartLine already computed."""

    sku = serializers.CharField(source="item.variant.sku")
    product_name = serializers.CharField(source="item.variant.product.name")
    variant_name = serializers.CharField(source="item.variant.name")
    quantity = serializers.IntegerField(source="item.quantity")
    unit_price = serializers.DecimalField(
        source="item.variant.price", max_digits=12, decimal_places=2
    )
    quantity_available = serializers.IntegerField()
    is_available = serializers.BooleanField()
    line_total = serializers.DecimalField(
        source="line_total.amount", max_digits=12, decimal_places=2
    )


class CartOutputSerializer(serializers.Serializer[CartContents]):
    """The whole answer to GET /api/cart/: every line, the total, the item count."""

    lines = CartItemOutputSerializer(many=True)
    total = serializers.DecimalField(source="total.amount", max_digits=12, decimal_places=2)
    item_count = serializers.IntegerField()
