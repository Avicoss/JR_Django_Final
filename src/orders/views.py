"""The checkout page and the order it produces.

Both views are for signed-in customers only. Order.customer is a required PROTECT
relation, so an order without an account behind it cannot exist; guest checkout would be
a different design, not a missing decorator (see the note in .workspace/STATE.md).

Nothing here decides anything about the purchase. The view validates what was typed,
hands it to orders.services.place_order and turns whatever comes back -- an order or a
typed refusal -- into a page.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext, ngettext
from django.views.decorators.http import require_http_methods, require_POST
from django.views.generic import ListView

from cart.selectors import CartContents, get_cart_contents
from cart.services import get_cart
from core.money import Money
from inventory.services import InsufficientStock
from orders.filters import OrderHistoryFilter
from orders.forms import CheckoutForm
from orders.models import Order
from orders.selectors import checkout_initial, get_customer_order, list_customer_orders
from orders.services import (
    CheckoutRefused,
    IdempotencyKeyRejected,
    VariantNoLongerSold,
    cancel_unpaid_order,
    new_idempotency_key,
    place_order,
)
from shipping.ports import (
    AddressNotServiceable,
    ShippingAddress,
    ShippingLine,
    UnknownShippingMethod,
)
from shipping.services import get_shipping_provider
from users.models import User

CHECKOUT_TEMPLATE = "orders/checkout.html"
SHIPPING_COST_TEMPLATE = "orders/partials/shipping_cost.html"

# One screenful: an order history is read a handful of rows at a time, not skimmed the
# way a catalogue grid is, so there is no reason to match PRODUCTS_PER_PAGE.
ORDERS_PER_PAGE = 10

# The query-string keys OrderHistoryFilter answers to. Read here, outside the filter
# set itself, only to tell an empty page with a filter in force apart from one with
# none -- the two empty states say different things.
_HISTORY_FILTER_KEYS = ("status", "placed_after", "placed_before")

# django-stubs types the generic views over the model they list, but Django itself
# implements no __class_getitem__ on them, so the parameter can only be written down
# where the type checker is the only reader -- the same shape catalog.views uses.
if TYPE_CHECKING:
    _OrderListView = ListView[Order]
else:
    _OrderListView = ListView

# The families of refusal a customer can be told about: the checkout's own, the
# warehouse's, and the carrier's. Anything else raised out of the service is a defect
# and belongs on the error page, not in a sentence about the cart.
CheckoutRefusal = (
    CheckoutRefused | InsufficientStock | AddressNotServiceable | UnknownShippingMethod
)


@login_required
@require_http_methods(["GET", "POST"])
def checkout(request: HttpRequest) -> HttpResponse:
    customer = _customer_of(request)
    if request.method == "POST":
        return _place_the_order(request, customer)
    # Drawn once per rendering of the page, so that every form a customer has open is a
    # separate intention to buy and every copy of one form is the same intention. The
    # delivery method defaults to whichever the active driver lists first, so the page
    # never assumes a code -- self_pickup among them -- that only the mock happens to
    # offer.
    initial = checkout_initial(customer) | {
        "idempotency_key": new_idempotency_key(),
        "shipping_method": _default_shipping_method_code(),
    }
    return _render_checkout(request, customer, CheckoutForm(initial=initial))


@login_required
@require_http_methods(["POST"])
def checkout_shipping_cost(request: HttpRequest) -> HttpResponse:
    """The delivery cost htmx swaps in when the customer changes the method.

    Reachable without JavaScript in the sense that nothing depends on it: the radio
    buttons are ordinary form controls, and a plain POST of the whole form computes the
    same figure through the same call inside place_order. This endpoint only saves the
    round trip of a full page render when htmx is there to make it.
    """
    customer = _customer_of(request)
    contents = get_cart_contents(get_cart(customer, request.session))
    method_code = request.POST.get("shipping_method") or _default_shipping_method_code()
    shipping_cost, shipping_error = _shipping_quote(method_code, request.POST, contents)
    grand_total = contents.total + shipping_cost if shipping_cost is not None else None
    return render(
        request,
        SHIPPING_COST_TEMPLATE,
        {
            "shipping_cost": shipping_cost,
            "shipping_error": shipping_error,
            "grand_total": grand_total,
        },
    )


class OrderHistoryView(LoginRequiredMixin, _OrderListView):
    """The signed-in customer's own orders, at /account/orders/, filtered and paginated.

    get_queryset is scoped through orders.selectors.list_customer_orders, which takes
    the customer alone -- request.user, read by _customer_of below, and nothing that
    arrived in the path, the query string or the body. There is no branch here that
    could be made to read another customer's history: the queryset this view ever
    narrows is already theirs before OrderHistoryFilter sees it.
    """

    template_name = "orders/history.html"
    partial_template_name = "orders/partials/order_results.html"
    context_object_name = "orders"
    paginate_by = ORDERS_PER_PAGE

    def get_queryset(self) -> QuerySet[Order]:
        self.order_filter = OrderHistoryFilter(
            self.request.GET, queryset=list_customer_orders(_customer_of(self.request))
        )
        filtered: QuerySet[Order] = self.order_filter.qs
        return filtered

    def get_template_names(self) -> list[str]:
        is_htmx = self.request.headers.get("HX-Request") == "true"
        restoring_history = self.request.headers.get("HX-History-Restore-Request") == "true"
        if is_htmx and not restoring_history:
            return [self.partial_template_name]
        return [self.template_name]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["order_filter"] = self.order_filter
        context["listing_url"] = self.request.path
        context["has_active_filters"] = any(
            self.request.GET.get(key) for key in _HISTORY_FILTER_KEYS
        )
        if context["is_paginated"]:
            paginator = context["paginator"]
            context["page_range"] = paginator.get_elided_page_range(context["page_obj"].number)
        return context


@login_required
def order_detail(request: HttpRequest, number: str) -> HttpResponse:
    order = get_customer_order(_customer_of(request), number)
    if order is None:
        # Somebody else's order and an order that does not exist answer identically. A
        # 403 on the first would confirm that the number is real.
        raise Http404
    return render(request, "orders/detail.html", {"order": order})


@login_required
@require_POST
def cancel_order(request: HttpRequest, number: str) -> HttpResponse:
    """Take back one of this customer's orders while it is still unpaid.

    POST only, and never a link: this releases stock and ends an order, which is not
    something a browser or a link scanner may do by following an address.
    """
    order = get_customer_order(_customer_of(request), number)
    if order is None:
        # Somebody else's order and an order that does not exist answer identically, the
        # same as order_detail above. A 403 on the first would confirm the number is real.
        raise Http404
    if cancel_unpaid_order(order.pk):
        messages.success(request, gettext("Your order has been cancelled."))
    else:
        # A second click, a payment that landed first, or a page open since before the
        # order shipped. The order page below says which, and none of them is an error.
        messages.info(request, gettext("This order can no longer be cancelled."))
    return redirect("orders:detail", number=order.number)


def _place_the_order(request: HttpRequest, customer: User) -> HttpResponse:
    form = CheckoutForm(request.POST)
    if not form.is_valid():
        return _render_checkout(request, customer, form)
    try:
        order = place_order(
            cart=get_cart(customer, request.session),
            customer=customer,
            delivery=form.delivery_details(),
            idempotency_key=form.cleaned_data["idempotency_key"],
            shipping_method_code=form.cleaned_data["shipping_method"],
        )
    except (
        CheckoutRefused,
        InsufficientStock,
        AddressNotServiceable,
        UnknownShippingMethod,
    ) as refusal:
        return _render_checkout(request, customer, form, refusal=refusal)
    # A redirect and not a rendered page: the order exists now, and a customer who
    # reloads the answer must not be re-posting the form that placed it.
    return redirect("orders:detail", number=order.number)


def _render_checkout(
    request: HttpRequest,
    customer: User,
    form: CheckoutForm,
    refusal: CheckoutRefusal | None = None,
) -> HttpResponse:
    contents = get_cart_contents(get_cart(customer, request.session))
    # The same source the browser is about to submit: form.data once the page has been
    # posted (valid or not), form.initial before it ever has. Either way this is a
    # preview of the exact call place_order makes, not a second opinion of its own.
    source: Mapping[str, object] = form.data if form.is_bound else form.initial
    method_code = str(source.get("shipping_method") or _default_shipping_method_code())
    shipping_cost, shipping_error = _shipping_quote(method_code, source, contents)
    grand_total = contents.total + shipping_cost if shipping_cost is not None else None
    return render(
        request,
        CHECKOUT_TEMPLATE,
        {
            "form": form,
            "cart_lines": contents.lines,
            "cart_total": contents.total,
            # Shadows the lazy value cart.context_processors puts in every context, so
            # the counter in the header is answered from the lines this page has already
            # read rather than by a second query.
            "cart_item_count": contents.item_count,
            "checkout_error": _refusal_message(refusal, contents) if refusal is not None else "",
            "shipping_cost": shipping_cost,
            "shipping_error": shipping_error,
            "grand_total": grand_total,
        },
    )


def _refusal_message(refusal: CheckoutRefusal, contents: CartContents) -> str:
    """The sentence a customer reads instead of the order they were expecting."""
    if isinstance(refusal, InsufficientStock):
        return _stock_message(refusal, contents)
    if isinstance(refusal, VariantNoLongerSold):
        return gettext(
            "%(product)s (%(variant)s) is no longer sold. Remove it from your cart to continue."
        ) % {"product": refusal.product_name, "variant": refusal.variant_name}
    if isinstance(refusal, IdempotencyKeyRejected):
        return gettext("This checkout form has expired. Reload the page and try again.")
    if isinstance(refusal, (AddressNotServiceable, UnknownShippingMethod)):
        return _shipping_refusal_message(refusal)
    return gettext("Your cart is empty, so there is nothing to order.")


def _shipping_quote(
    method_code: str, address_fields: Mapping[str, object], contents: CartContents
) -> tuple[Money | None, str]:
    """The cost to show for `method_code`, or the sentence to show instead of a price.

    Calls the same port method place_order calls at submission, under the same
    settings, so a figure shown here can never disagree with the one an order gets.
    """
    provider = get_shipping_provider()
    address = ShippingAddress(
        # The storefront collects no country (3.3's decision, unchanged here): the shop
        # ships within Ukraine only, so every address this page can build is one.
        country="UA",
        region=str(address_fields.get("region", "")),
        city=str(address_fields.get("city", "")),
        street=str(address_fields.get("street", "")),
        building=str(address_fields.get("building", "")),
        postal_code=str(address_fields.get("postal_code", "")),
    )
    lines = [
        ShippingLine(quantity=line.item.quantity, unit_price=line.item.variant.price_money)
        for line in contents.lines
    ]
    try:
        return provider.quote(method_code, lines=lines, address=address), ""
    except (AddressNotServiceable, UnknownShippingMethod) as refusal:
        return None, _shipping_refusal_message(refusal)


def _shipping_refusal_message(refusal: AddressNotServiceable | UnknownShippingMethod) -> str:
    if isinstance(refusal, UnknownShippingMethod):
        return gettext("Choose a delivery method to continue.")
    if refusal.reason == AddressNotServiceable.OUTSIDE_UKRAINE:
        return gettext("We currently deliver within Ukraine only.")
    return gettext("Courier delivery is only available within %(city)s.") % {"city": refusal.detail}


def _default_shipping_method_code() -> str:
    return get_shipping_provider().list_methods()[0].code


def _stock_message(refusal: InsufficientStock, contents: CartContents) -> str:
    """Which line the warehouse could not cover, and how many of it were left.

    The figure comes from the refusal rather than from a second look at the shelf: the
    warehouse read it under the lock that said no, and asking again here would answer
    from a different moment.
    """
    product = _line_labels(contents).get(refusal.variant_sku, refusal.variant_sku)
    if refusal.available <= 0:
        return gettext("%(product)s has just sold out. Remove it from your cart to continue.") % {
            "product": product
        }
    return ngettext(
        "Only %(count)d of %(product)s is left. Lower the quantity to continue.",
        "Only %(count)d of %(product)s are left. Lower the quantity to continue.",
        refusal.available,
    ) % {"count": refusal.available, "product": product}


def _line_labels(contents: CartContents) -> dict[str, str]:
    return {
        line.item.variant.sku: f"{line.item.variant.product.name} ({line.item.variant.name})"
        for line in contents.lines
    }


def _customer_of(request: HttpRequest) -> User:
    # login_required has already answered this; django-stubs types request.user for the
    # general case, where it may also be an AnonymousUser.
    return cast(User, request.user)
