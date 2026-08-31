"""The cart page and the three operations that change it.

Every operation is POST only. A GET that changed a cart would be followed by a link
checker, a prefetching browser and every crawler that ever saw the address.

None of these views reads a cart identifier from the request. The cart is whichever one
cart.services resolves from the session or from the authenticated user, and there is no
parameter that can point at another.
"""

from typing import Any

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext, ngettext
from django.views.decorators.http import require_POST

from cart.forms import CartLineForm, CartQuantityForm
from cart.selectors import get_cart_contents
from cart.services import (
    NotEnoughStock,
    add_to_cart,
    get_cart,
    get_or_create_cart,
    remove_from_cart,
    set_cart_item_quantity,
)

ADD_STATUS_TEMPLATE = "cart/partials/add_status.html"
CART_PANEL_TEMPLATE = "cart/partials/cart_panel.html"


def cart_detail(request: HttpRequest) -> HttpResponse:
    return render(request, "cart/detail.html", _cart_context(request))


@require_POST
def add_item(request: HttpRequest) -> HttpResponse:
    form = CartQuantityForm(request.POST)
    if not form.is_valid():
        return _add_response(request, error=_first_error(form))
    # Only here, once the input is known to be good, so that a bad request cannot open
    # a cart row and hand out a session cookie for nothing.
    cart = get_or_create_cart(request.user, request.session)
    try:
        add_to_cart(cart, form.cleaned_data["sku"], form.cleaned_data["quantity"])
    except NotEnoughStock as refusal:
        return _add_response(request, error=_stock_message(refusal))
    return _add_response(request, message=gettext("Added to your cart."))


@require_POST
def update_item(request: HttpRequest) -> HttpResponse:
    form = CartQuantityForm(request.POST)
    if not form.is_valid():
        return _cart_response(request, error=_first_error(form))
    cart = get_cart(request.user, request.session)
    if cart is None:
        return _cart_response(request, error=gettext("Your cart is empty."))
    try:
        set_cart_item_quantity(cart, form.cleaned_data["sku"], form.cleaned_data["quantity"])
    except NotEnoughStock as refusal:
        return _cart_response(request, error=_stock_message(refusal))
    return _cart_response(request, message=gettext("Cart updated."))


@require_POST
def remove_item(request: HttpRequest) -> HttpResponse:
    form = CartLineForm(request.POST)
    if not form.is_valid():
        return _cart_response(request, error=_first_error(form))
    cart = get_cart(request.user, request.session)
    if cart is not None:
        remove_from_cart(cart, form.cleaned_data["sku"])
    return _cart_response(request, message=gettext("Removed from your cart."))


def _cart_context(request: HttpRequest) -> dict[str, Any]:
    contents = get_cart_contents(get_cart(request.user, request.session))
    return {
        "cart_lines": contents.lines,
        "cart_total": contents.total,
        # Shadows the lazy value cart.context_processors puts in every context, so the
        # counter in the header is answered from the rows this page has already read
        # rather than by a second query.
        "cart_item_count": contents.item_count,
    }


def _add_response(request: HttpRequest, *, message: str = "", error: str = "") -> HttpResponse:
    """The outcome of an add, either as the fragment beside the button or as a redirect.

    The fragment is served with 200 even when the addition was refused. htmx swaps a
    2xx body and leaves a 4xx alone, so a status code here would decide whether the
    customer is told anything, and "we could not add this, and this is why" is exactly
    what they need to see. The refusal is in the text, and nothing on the server
    changed either way.
    """
    if _is_htmx(request):
        contents = get_cart_contents(get_cart(request.user, request.session))
        return render(
            request,
            ADD_STATUS_TEMPLATE,
            {
                "status_message": message,
                "status_error": error,
                "cart_item_count": contents.item_count,
                "swap_count_out_of_band": True,
            },
        )
    _remember(request, message=message, error=error)
    return redirect("cart:detail")


def _cart_response(request: HttpRequest, *, message: str = "", error: str = "") -> HttpResponse:
    """The cart panel after a change, or a redirect back to the page holding it."""
    if _is_htmx(request):
        context = _cart_context(request)
        context["status_message"] = message
        context["status_error"] = error
        context["swap_count_out_of_band"] = True
        return render(request, CART_PANEL_TEMPLATE, context)
    _remember(request, message=message, error=error)
    return redirect("cart:detail")


def _remember(request: HttpRequest, *, message: str, error: str) -> None:
    if error:
        messages.error(request, error)
    elif message:
        messages.success(request, message)


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get("HX-Request") == "true"


def _first_error(form: CartLineForm) -> str:
    # Only reached after is_valid() returned False, so there is at least one error and
    # no empty case to guard.
    return str(next(iter(form.errors.values()))[0])


def _stock_message(refusal: NotEnoughStock) -> str:
    if refusal.available <= 0:
        return gettext("This item is out of stock.")
    return ngettext(
        "Only %(count)d of this item is left in stock.",
        "Only %(count)d of this item are left in stock.",
        refusal.available,
    ) % {"count": refusal.available}
