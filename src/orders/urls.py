from django.urls import path

from orders.views import (
    OrderHistoryView,
    cancel_order,
    checkout,
    checkout_shipping_cost,
    order_detail,
)

app_name = "orders"

# The order is addressed by its number and not by its primary key. The number is what a
# customer reads out to support, it publishes no count of the shop's orders, and it is
# fifty random bits rather than an integer somebody can walk.
urlpatterns = [
    path("checkout/", checkout, name="checkout"),
    # htmx-only: recomputes the delivery cost when the method changes, without a page
    # reload. A plain POST to `checkout` above works identically without this route.
    path("checkout/shipping-cost/", checkout_shipping_cost, name="checkout-shipping-cost"),
    # Under account/ rather than beside the two routes above: this is the personal
    # cabinet's own page (techtask section 3.5), not a step of placing an order.
    path("account/orders/", OrderHistoryView.as_view(), name="history"),
    path("orders/<str:number>/", order_detail, name="detail"),
    # POST only: it releases the order's stock reservation and ends the order.
    path("orders/<str:number>/cancel/", cancel_order, name="cancel"),
]
