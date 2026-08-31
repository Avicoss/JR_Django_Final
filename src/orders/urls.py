from django.urls import path

from orders.views import (
    OrderHistoryView,
    cancel_order,
    checkout,
    checkout_totals,
    order_detail,
)

app_name = "orders"

# The order is addressed by its number and not by its primary key. The number is what a
# customer reads out to support, it publishes no count of the shop's orders, and it is
# fifty random bits rather than an integer somebody can walk.
urlpatterns = [
    path("checkout/", checkout, name="checkout"),
    # htmx-only: recomputes the discount, the delivery cost and the total whenever
    # either of the two answers they depend on changes, without a page reload. A plain
    # POST to `checkout` above works identically without this route.
    path("checkout/totals/", checkout_totals, name="checkout-totals"),
    # The name this route had while it only priced delivery, kept pointing at the same
    # view. This is the expand half of ADR 0017 applied to an address rather than to a
    # column: a rollout serves two releases at once, and a checkout page loaded by the
    # previous one goes on posting here for as long as that tab is open. Without this it
    # would get a 404 and its summary would quietly stop updating while the page still
    # looked right -- and the customer would only find out at the total.
    #
    # Nothing renders this path any more; only an already-loaded page asks for it.
    # Deleting it is the contract half, due one release after this one has shipped, not a
    # tidy-up somebody does in the same commit.
    path("checkout/shipping-cost/", checkout_totals, name="checkout-shipping-cost"),
    # Under account/ rather than beside the checkout routes above: this is the personal
    # cabinet's own page (techtask section 3.5), not a step of placing an order.
    path("account/orders/", OrderHistoryView.as_view(), name="history"),
    path("orders/<str:number>/", order_detail, name="detail"),
    # POST only: it releases the order's stock reservation and ends the order.
    path("orders/<str:number>/cancel/", cancel_order, name="cancel"),
]
