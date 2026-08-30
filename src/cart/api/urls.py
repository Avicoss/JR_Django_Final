from django.urls import path

from cart.api.views import CartItemView, CartView

app_name = "cart-api"

# Mounted at /api/cart/ in config.urls. The four methods techtask 3.7 lists sit on the
# cart itself; items/<sku>/ is this module's own addition, a narrower resource for
# removing one line without asking every proxy on the way here to forward a DELETE body.
urlpatterns = [
    path("", CartView.as_view(), name="cart"),
    path("items/<str:sku>/", CartItemView.as_view(), name="cart-item"),
]
