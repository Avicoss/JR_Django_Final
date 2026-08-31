"""The one place a domain exception becomes an API response.

Every resource lets the exceptions orders.services, cart.services, inventory.services,
reviews.services, promotions.services and shipping.ports already define propagate out of
the view instead of
building a Response by hand -- exactly the exceptions the storefront's own views catch,
raised by the same services the API calls. DRF hands anything a view does not catch to
whatever REST_FRAMEWORK["EXCEPTION_HANDLER"] names, which is this function; a new
domain exception a future resource needs to answer is registered once, here, rather
than caught and formatted again in every view that might raise it.

A response carries three things: a stable `code` an API client can switch on without
reading a sentence in any language; whatever fields the exception itself carries
-- InsufficientStock's variant_sku, requested and available, exactly the reason
inventory.services attaches them instead of leaving a caller to parse a message out of
`str(exc)`; and `detail`, the exception's own English sentence, kept only for a human
reading the response by hand. Nothing here is translated, and nothing here needs to be:
once a client owns `code` and the data fields, the wording of `detail` is no longer
part of the contract.

DRF's own Throttled is given the same treatment on the way past, because it is the one
refusal DRF answers without a `code` -- see core.ratelimit, which also answers the other
429 this project can produce, an axes lockout, in this same shape.
"""

from collections.abc import Callable
from typing import Any

from rest_framework import status
from rest_framework.exceptions import Throttled
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from cart.services import NotEnoughStock
from core.ratelimit import THROTTLED
from inventory.services import InsufficientStock
from orders.services import (
    CheckoutRefused,
    EmptyCart,
    IdempotencyKeyRejected,
    VariantNoLongerSold,
)
from promotions.services import (
    DiscountAlreadyUsed,
    DiscountExceedsOrder,
    DiscountExhausted,
    DiscountExpired,
    DiscountNotYetValid,
    DiscountRefused,
    OrderBelowDiscountMinimum,
    UnknownDiscountCode,
)
from reviews.services import AlreadyReviewed, NotEligible
from shipping.ports import AddressNotServiceable, UnknownShippingMethod

_FieldsOf = Callable[[Any], dict[str, Any]]


def _no_fields(exc: Exception) -> dict[str, Any]:
    return {}


def _insufficient_stock_fields(exc: InsufficientStock) -> dict[str, Any]:
    return {"variant_sku": exc.variant_sku, "requested": exc.requested, "available": exc.available}


def _not_enough_stock_fields(exc: NotEnoughStock) -> dict[str, Any]:
    return {"available": exc.available}


def _variant_no_longer_sold_fields(exc: VariantNoLongerSold) -> dict[str, Any]:
    return {
        "variant_sku": exc.variant_sku,
        "product_name": exc.product_name,
        "variant_name": exc.variant_name,
    }


def _unknown_discount_code_fields(exc: UnknownDiscountCode) -> dict[str, Any]:
    return {"discount_code": exc.discount_code}


def _discount_already_used_fields(exc: DiscountAlreadyUsed) -> dict[str, Any]:
    return {"per_customer_limit": exc.per_customer_limit}


def _order_below_discount_minimum_fields(exc: OrderBelowDiscountMinimum) -> dict[str, Any]:
    # str() rather than the Decimal itself: DRF's JSON encoder turns a Decimal into a
    # float, and a float is the one thing this project never lets near an amount of
    # money. The client parses a decimal string, the way it does for every price the
    # API already returns.
    return {"minimum_order_value": str(exc.minimum_order_value)}


def _unknown_shipping_method_fields(exc: UnknownShippingMethod) -> dict[str, Any]:
    return {"shipping_method": exc.method_code}


def _address_not_serviceable_fields(exc: AddressNotServiceable) -> dict[str, Any]:
    return {
        "shipping_method": exc.method_code,
        "reason": exc.reason,
        # The one further fact AddressNotServiceable carries (see shipping.ports): the
        # city courier delivery is limited to, empty for the other reason. Named apart
        # from the response's own `detail` key, which is the exception's message.
        "courier_city": exc.detail,
    }


# Exception type -> (HTTP status, stable code, the fields it carries beyond `detail`).
# Checked in order with isinstance(), most specific first: IdempotencyKeyRejected,
# VariantNoLongerSold and EmptyCart are all CheckoutRefused, and each needs its own
# entry ahead of the generic one or that generic entry would catch it first.
_DOMAIN_ERRORS: tuple[tuple[type[Exception], int, str, _FieldsOf], ...] = (
    (InsufficientStock, status.HTTP_409_CONFLICT, "insufficient_stock", _insufficient_stock_fields),
    (NotEnoughStock, status.HTTP_409_CONFLICT, "insufficient_stock", _not_enough_stock_fields),
    (IdempotencyKeyRejected, status.HTTP_409_CONFLICT, "idempotency_key_conflict", _no_fields),
    (
        VariantNoLongerSold,
        status.HTTP_400_BAD_REQUEST,
        "variant_no_longer_sold",
        _variant_no_longer_sold_fields,
    ),
    (EmptyCart, status.HTTP_400_BAD_REQUEST, "empty_cart", _no_fields),
    (
        UnknownShippingMethod,
        status.HTTP_400_BAD_REQUEST,
        "unknown_shipping_method",
        _unknown_shipping_method_fields,
    ),
    (
        AddressNotServiceable,
        status.HTTP_400_BAD_REQUEST,
        "address_not_serviceable",
        _address_not_serviceable_fields,
    ),
    (CheckoutRefused, status.HTTP_400_BAD_REQUEST, "checkout_refused", _no_fields),
    # Seven named ways a discount code can be refused, and an eighth that catches whatever
    # promotions.services grows next, so a new refusal is a wrong `code` rather than a
    # 500. Two of them are 409 and the rest 400, on the same line the entries above
    # draw: a request that named something wrong is a 400, while a code that ran out or
    # has already been spent by this account is the request arriving too late, which is
    # what insufficient_stock and already_reviewed are.
    (
        UnknownDiscountCode,
        status.HTTP_400_BAD_REQUEST,
        "unknown_discount_code",
        _unknown_discount_code_fields,
    ),
    (DiscountNotYetValid, status.HTTP_400_BAD_REQUEST, "discount_not_yet_valid", _no_fields),
    (DiscountExpired, status.HTTP_400_BAD_REQUEST, "discount_expired", _no_fields),
    (DiscountExhausted, status.HTTP_409_CONFLICT, "discount_exhausted", _no_fields),
    (
        DiscountAlreadyUsed,
        status.HTTP_409_CONFLICT,
        "discount_already_used",
        _discount_already_used_fields,
    ),
    (
        OrderBelowDiscountMinimum,
        status.HTTP_400_BAD_REQUEST,
        "order_below_discount_minimum",
        _order_below_discount_minimum_fields,
    ),
    (DiscountExceedsOrder, status.HTTP_400_BAD_REQUEST, "discount_exceeds_order", _no_fields),
    (DiscountRefused, status.HTTP_400_BAD_REQUEST, "discount_refused", _no_fields),
    (NotEligible, status.HTTP_403_FORBIDDEN, "not_eligible_to_review", _no_fields),
    (AlreadyReviewed, status.HTTP_409_CONFLICT, "already_reviewed", _no_fields),
)


def domain_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    response = drf_exception_handler(exc, context)
    if response is not None:
        if isinstance(exc, Throttled):
            # The one refusal DRF formats itself and leaves without a code. Its
            # Retry-After header, set by the handler above, is untouched.
            response.data = {"code": THROTTLED, "detail": str(exc.detail)}
        return response
    for exception_type, http_status, code, fields_of in _DOMAIN_ERRORS:
        if isinstance(exc, exception_type):
            return Response(
                {"code": code, "detail": str(exc), **fields_of(exc)}, status=http_status
            )
    return None
