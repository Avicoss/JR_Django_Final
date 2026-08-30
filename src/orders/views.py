"""The checkout page and the order it produces.

Both views are for signed-in customers only. Order.customer is a required PROTECT
relation, so an order without an account behind it cannot exist; guest checkout would be
a different design, not a missing decorator (see the note in .workspace/STATE.md).

Nothing here decides anything about the purchase. The view validates what was typed,
hands it to orders.services.place_order and turns whatever comes back -- an order or a
typed refusal -- into a page.
"""

from typing import cast

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext, ngettext
from django.views.decorators.http import require_http_methods

from cart.selectors import CartContents, get_cart_contents
from cart.services import get_cart
from inventory.services import InsufficientStock
from orders.forms import CheckoutForm
from orders.selectors import checkout_initial, get_customer_order
from orders.services import (
    CheckoutRefused,
    IdempotencyKeyRejected,
    VariantNoLongerSold,
    new_idempotency_key,
    place_order,
)
from users.models import User

CHECKOUT_TEMPLATE = "orders/checkout.html"

# The two families of refusal a customer can be told about: the checkout's own, and the
# warehouse's. Anything else raised out of the service is a defect and belongs on the
# error page, not in a sentence about the cart.
CheckoutRefusal = CheckoutRefused | InsufficientStock


@login_required
@require_http_methods(["GET", "POST"])
def checkout(request: HttpRequest) -> HttpResponse:
    customer = _customer_of(request)
    if request.method == "POST":
        return _place_the_order(request, customer)
    # Drawn once per rendering of the page, so that every form a customer has open is a
    # separate intention to buy and every copy of one form is the same intention.
    initial = checkout_initial(customer) | {"idempotency_key": new_idempotency_key()}
    return _render_checkout(request, customer, CheckoutForm(initial=initial))


@login_required
def order_detail(request: HttpRequest, number: str) -> HttpResponse:
    order = get_customer_order(_customer_of(request), number)
    if order is None:
        # Somebody else's order and an order that does not exist answer identically. A
        # 403 on the first would confirm that the number is real.
        raise Http404
    return render(request, "orders/detail.html", {"order": order})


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
        )
    except (CheckoutRefused, InsufficientStock) as refusal:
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
    return gettext("Your cart is empty, so there is nothing to order.")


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
