"""POST, GET on /api/orders/, and GET/PATCH/PUT/DELETE on /api/orders/<number>/.

Every write goes through orders.services: creation through place_order, and every one
of PATCH, PUT and DELETE through cancel_unpaid_order -- the only status change a
customer may ever ask for (ADR 0010 leaves the paid-order half of cancel_order to the
shop, not the customer). techtask 3.7 lists three verbs for "change status or cancel";
this module answers all three with the one transition the domain actually grants a
customer, rather than inventing a second one no service backs.

Orders are looked up by number, never by primary key: number is the identifier the
domain already treats as an order's own -- printed on the confirmation, quoted to
support, and deliberately drawn at random rather than counted so it discloses nothing
about the shop's turnover (orders.models.generate_order_number). Exposing the
sequential pk in its place would undo that on the one client where a bot can walk it.

get_queryset() is scoped to the authenticated customer for every action, list included.
DRF's GenericAPIView.get_object() filters through get_queryset() before it ever reads
the URL's number, so an order that is not this customer's is never fetched at all --
list_customer_orders and get_customer_order give the storefront the same property, the
same way, and this is the same rule structural rather than checked.

place_order's own refusals -- EmptyCart, VariantNoLongerSold, IdempotencyKeyRejected,
InsufficientStock, AddressNotServiceable, UnknownShippingMethod -- are not caught here.
They propagate to core.api.exceptions.domain_exception_handler, the one place any
resource's domain refusal becomes a response with a stable `code` and the exception's
own fields, rather than a sentence a client would have to parse.
"""

from typing import Any, cast

from django.db.models import QuerySet
from rest_framework import status
from rest_framework.mixins import CreateModelMixin, ListModelMixin, RetrieveModelMixin
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.serializers import BaseSerializer
from rest_framework.viewsets import GenericViewSet

from cart.services import get_cart
from orders.api.permissions import IsOrderOwner
from orders.api.serializers import (
    OrderCreateSerializer,
    OrderDetailSerializer,
    OrderListSerializer,
)
from orders.models import Order
from orders.selectors import list_customer_orders
from orders.services import cancel_unpaid_order, place_order
from users.models import User

# The header a client's idempotency key travels in, rather than a field in the order's
# own body: the key names the request being retried, not a property of the order, and
# a header is what an HTTP client's own retry logic resends unchanged when a response is
# lost -- a body field would ask every caller to thread it through by hand. It is
# required rather than defaulted on the server: a key place_order never saw twice gives
# no protection, and generating one here when a caller omits the header would hide that
# fact instead of refusing it (see .workspace/STATE.md's note on task 5.2 for the
# alternatives this ruled out).
IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"


class OrderViewSet(ListModelMixin, RetrieveModelMixin, CreateModelMixin, GenericViewSet[Order]):
    # Spelled out rather than inherited from REST_FRAMEWORK's default, which is the same
    # IsAuthenticated: the most valuable resource in this API is the last one that should
    # read as "whatever the settings happen to say today". IsOrderOwner is the second of
    # the two independent answers to "whose order is this" -- see orders.api.permissions
    # for why it is not the same check the queryset already makes.
    permission_classes = [IsAuthenticated, IsOrderOwner]
    lookup_field = "number"

    def get_queryset(self) -> QuerySet[Order]:
        customer = cast(User, self.request.user)
        if self.action == "list":
            return list_customer_orders(customer)
        # The same base query orders.selectors.get_customer_order runs, minus the
        # number filter get_object() applies from the URL itself.
        return Order.objects.filter(customer=customer).prefetch_related("items")

    def get_serializer_class(self) -> type[BaseSerializer[Order]]:
        if self.action == "create":
            return OrderCreateSerializer
        if self.action == "list":
            return OrderListSerializer
        return OrderDetailSerializer

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        idempotency_key = request.headers.get(IDEMPOTENCY_KEY_HEADER)
        if not idempotency_key:
            return Response(
                {
                    "code": "idempotency_key_required",
                    "detail": f"The {IDEMPOTENCY_KEY_HEADER} header is required.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = cast(OrderCreateSerializer, self.get_serializer(data=request.data))
        serializer.is_valid(raise_exception=True)
        customer = cast(User, request.user)
        # Anything place_order refuses over -- EmptyCart, VariantNoLongerSold,
        # IdempotencyKeyRejected, InsufficientStock, a shipping refusal -- propagates
        # to core.api.exceptions.domain_exception_handler rather than being caught here.
        order = place_order(
            cart=get_cart(customer, request.session),
            customer=customer,
            delivery=serializer.delivery_details(),
            idempotency_key=idempotency_key,
            shipping_method_code=serializer.validated_data["shipping_method"],
        )
        return Response(OrderDetailSerializer(order).data, status=status.HTTP_201_CREATED)

    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return self._cancel()

    def partial_update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return self._cancel()

    def destroy(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return self._cancel()

    def _cancel(self) -> Response:
        # get_object() runs get_queryset(), already scoped to this customer, so there
        # is no order here that is not theirs to cancel.
        order = self.get_object()
        if not cancel_unpaid_order(order.pk):
            # A second click, a payment that landed first, or an order already
            # shipped -- an ordinary answer, the same one orders.views.cancel_order
            # gives the storefront, not a defect to raise 500 over. cancel_unpaid_order
            # answers with a bool by design (see its docstring), so there is no
            # exception here for core.api.exceptions to translate.
            return Response(
                {
                    "code": "order_not_cancellable",
                    "detail": "This order can no longer be cancelled.",
                },
                status=status.HTTP_409_CONFLICT,
            )
        order.refresh_from_db()
        return Response(OrderDetailSerializer(order).data)
