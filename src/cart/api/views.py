"""GET, POST, PATCH and DELETE /api/cart/, and DELETE /api/cart/items/<sku>/.

An API client carries no session (ADR 0002's token lives in one), so there is no
anonymous cart to resolve here -- only an authenticated customer's own, exactly the
branch cart.services.get_cart and get_or_create_cart already take when handed a real
User instead of a session token. IsAuthenticated, already the project's default
permission class, is what makes that the only branch this view can ever reach; nothing
below repeats the check.

Every operation calls a cart.services function and nothing else decides what happens to
a line: adding sums into what is already there, updating sets an exact quantity,
clearing empties every line and removing one drops a single line. DELETE on /api/cart/
itself acts on the resource the address names -- the cart -- so it clears it, the same
way DELETE on any other resource in this API removes what that address is; taking out
one line is a distinct address, /api/cart/items/<sku>/, because it names a narrower
resource and because a DELETE body is not something every client, proxy or load
balancer is guaranteed to forward.

Stock refusals (cart.services.NotEnoughStock) are not caught here: they propagate to
core.api.exceptions.domain_exception_handler, the one place a domain refusal becomes a
response, the same as every other resource's.
"""

from rest_framework import status
from rest_framework.generics import get_object_or_404
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from cart.api.serializers import CartOutputSerializer, CartQuantitySerializer
from cart.selectors import get_cart_contents
from cart.services import (
    add_to_cart,
    clear_cart,
    get_cart,
    get_or_create_cart,
    remove_from_cart,
    set_cart_item_quantity,
)
from catalog.models import ProductVariant

# Not a domain refusal -- place_order and the rest of core.api.exceptions' table answer
# for what a service actually raises, and cart.services never raises anything over an
# operation that simply has no cart to act on yet. This is the API layer's own reading
# of that: PATCH and an item removal both need an existing cart to act on, and there is
# no cart.services call that would tell them so.
_CART_EMPTY = {"code": "cart_empty", "detail": "There is no cart to act on yet."}


class CartView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request: Request) -> Response:
        contents = get_cart_contents(get_cart(request.user, request.session))
        return Response(CartOutputSerializer(contents).data)

    def post(self, request: Request) -> Response:
        serializer = CartQuantitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cart = get_or_create_cart(request.user, request.session)
        add_to_cart(cart, serializer.validated_data["sku"], serializer.validated_data["quantity"])
        return self.get(request)

    def patch(self, request: Request) -> Response:
        serializer = CartQuantitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cart = get_cart(request.user, request.session)
        if cart is None:
            return Response(_CART_EMPTY, status=status.HTTP_404_NOT_FOUND)
        set_cart_item_quantity(
            cart, serializer.validated_data["sku"], serializer.validated_data["quantity"]
        )
        return self.get(request)

    def delete(self, request: Request) -> Response:
        cart = get_cart(request.user, request.session)
        if cart is not None:
            clear_cart(cart)
        return self.get(request)


class CartItemView(APIView):
    """DELETE /api/cart/items/<sku>/: take one line out, named entirely by the address.

    No body: a DELETE's body is not guaranteed to survive every proxy and client on the
    way here, which is the reason this line moved off /api/cart/ in the first place.
    """

    permission_classes = [IsAuthenticated]

    def delete(self, request: Request, sku: str) -> Response:
        cart = get_cart(request.user, request.session)
        if cart is None:
            return Response(_CART_EMPTY, status=status.HTTP_404_NOT_FOUND)
        # The same queryset cart.forms.CartLineForm validates a body's sku against:
        # every variant, inactive ones included, because a line can be sitting in the
        # cart for a variant withdrawn from the catalogue after it was added, and
        # removing it must still work.
        variant: ProductVariant = get_object_or_404(
            ProductVariant.objects.select_related("product"), sku=sku
        )
        remove_from_cart(cart, variant)
        contents = get_cart_contents(cart)
        return Response(CartOutputSerializer(contents).data)
