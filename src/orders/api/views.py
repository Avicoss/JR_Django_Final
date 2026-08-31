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
InsufficientStock, AddressNotServiceable, UnknownShippingMethod, and the seven ways
promotions.services can refuse a discount code -- are not caught here.
They propagate to core.api.exceptions.domain_exception_handler, the one place any
resource's domain refusal becomes a response with a stable `code` and the exception's
own fields, rather than a sentence a client would have to parse.
"""

from typing import Any, cast

from django.db.models import QuerySet
from drf_spectacular.utils import (
    OpenApiExample,
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_view,
)
from rest_framework import status
from rest_framework.mixins import CreateModelMixin, ListModelMixin, RetrieveModelMixin
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.serializers import BaseSerializer
from rest_framework.viewsets import GenericViewSet

from cart.services import get_cart
from core.api.serializers import ErrorResponseSerializer
from orders.api.metadata import OrderMetadata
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
# fact instead of refusing it.
IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"

_IDEMPOTENCY_KEY_PARAMETER = OpenApiParameter(
    name=IDEMPOTENCY_KEY_HEADER,
    type=str,
    location=OpenApiParameter.HEADER,
    required=True,
    description=(
        "Names the request being placed, so that retrying a POST whose response was lost "
        "places the order once rather than twice: the same key given twice for the same "
        "cart returns the order it already placed, and given twice for two different "
        'carts is refused with code "idempotency_key_conflict". There is no default -- a '
        "key generated here instead of by the caller would protect nothing."
    ),
)

_ORDER_CREATE_RESPONSES = {
    201: OrderDetailSerializer,
    400: OpenApiResponse(
        response=ErrorResponseSerializer,
        description=(
            'The Idempotency-Key header is missing (code: "idempotency_key_required"), the '
            'cart is empty (code: "empty_cart"), a line holds a variant withdrawn from the '
            'catalogue (code: "variant_no_longer_sold"), the shipping method is not one the '
            'shop offers (code: "unknown_shipping_method"), the address is outside where '
            'it delivers (code: "address_not_serviceable"), or the discount code cannot be '
            'applied -- no such code (code: "unknown_discount_code"), the campaign has not '
            'opened yet (code: "discount_not_yet_valid"), it has closed (code: '
            '"discount_expired"), the cart is below the threshold of the campaign, which the '
            'response carries as minimum_order_value (code: "order_below_discount_minimum"), '
            "or the code is worth more than the items it applies to (code: "
            '"discount_exceeds_order").'
        ),
    ),
    409: OpenApiResponse(
        response=ErrorResponseSerializer,
        description=(
            'Not enough stock for a line (code: "insufficient_stock"), this '
            "Idempotency-Key already placed a different order (code: "
            '"idempotency_key_conflict"), every use of the discount code has been taken '
            '(code: "discount_exhausted"), or this account has already used it as often as '
            "the campaign allows, which the response carries as per_customer_limit (code: "
            '"discount_already_used").'
        ),
    ),
}

_ORDER_CREATE_EXAMPLE = OpenApiExample(
    "Place an order",
    value={
        "contact_email": "olena@example.com",
        "contact_phone": "+380501112233",
        "recipient_name": "Olena Kravets",
        "recipient_phone": "+380504445566",
        "region": "Lvivska",
        "city": "Lviv",
        "street": "Svobody",
        "building": "5",
        "apartment": "",
        "postal_code": "79000",
        "shipping_method": "self_pickup",
        "discount_code": "SPRING25",
    },
    request_only=True,
)

# PUT, PATCH and DELETE on an order all mean the one transition ADR 0010 grants a
# customer: cancelling it while it is still unpaid. None of the three reads a body.
_CANCEL_DESCRIPTION = (
    "Accepts no body. The only status change a customer may ask for on their own order "
    "is cancelling it while it is still awaiting payment, and this is that transition -- "
    "not an update of the order's fields, which nothing here accepts."
)
_CANCEL_RESPONSES = {
    200: OrderDetailSerializer,
    404: OpenApiResponse(description="No order with this number exists for this customer."),
    409: OpenApiResponse(
        response=ErrorResponseSerializer,
        description=(
            "The order has already moved past awaiting payment -- paid, shipped, delivered "
            "or already cancelled -- and cancelling it is no longer on offer. code: "
            '"order_not_cancellable".'
        ),
    ),
}


@extend_schema_view(
    # filters=False: neither filterset_class nor filterset_fields is set on this
    # viewset, so DjangoFilterBackend, present only because it is the project's
    # default, filters nothing here -- and without this, generating its schema calls
    # get_queryset() with no authenticated caller to scope by, which is exactly the
    # AnonymousUser failure this decorator exists to avoid triggering.
    list=extend_schema(responses={200: OrderListSerializer}, filters=False),
    retrieve=extend_schema(
        responses={
            200: OrderDetailSerializer,
            404: OpenApiResponse(description="No order with this number exists for this customer."),
        }
    ),
    create=extend_schema(
        parameters=[_IDEMPOTENCY_KEY_PARAMETER],
        request=OrderCreateSerializer,
        responses=_ORDER_CREATE_RESPONSES,
        examples=[_ORDER_CREATE_EXAMPLE],
    ),
    update=extend_schema(
        request=None, responses=_CANCEL_RESPONSES, description=_CANCEL_DESCRIPTION
    ),
    partial_update=extend_schema(
        request=None, responses=_CANCEL_RESPONSES, description=_CANCEL_DESCRIPTION
    ),
    destroy=extend_schema(
        request=None, responses=_CANCEL_RESPONSES, description=_CANCEL_DESCRIPTION
    ),
)
class OrderViewSet(ListModelMixin, RetrieveModelMixin, CreateModelMixin, GenericViewSet[Order]):
    # Spelled out rather than inherited from REST_FRAMEWORK's default, which is the same
    # IsAuthenticated: the most valuable resource in this API is the last one that should
    # read as "whatever the settings happen to say today". IsOrderOwner is the second of
    # the two independent answers to "whose order is this" -- see orders.api.permissions
    # for why it is not the same check the queryset already makes.
    permission_classes = [IsAuthenticated, IsOrderOwner]
    lookup_field = "number"
    # SimpleMetadata would otherwise describe PUT's body as OrderDetailSerializer's
    # fields -- see orders.api.metadata for why, and why PATCH and DELETE are unaffected.
    metadata_class = OrderMetadata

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
        # IdempotencyKeyRejected, InsufficientStock, a shipping refusal, a discount
        # refusal -- propagates to core.api.exceptions.domain_exception_handler rather
        # than being caught here.
        order = place_order(
            cart=get_cart(customer, request.session),
            customer=customer,
            delivery=serializer.delivery_details(),
            idempotency_key=idempotency_key,
            shipping_method_code=serializer.validated_data["shipping_method"],
            discount_code=serializer.validated_data["discount_code"],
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
