from django.urls import path

from cart.views import add_item, cart_detail, remove_item, update_item

app_name = "cart"

# No address here carries a cart id or a cart token, and none ever will. A URL travels
# in the Referer header, in the browser's history and through every proxy log on the
# way; the token is the whole of an anonymous customer's claim on their cart, and the
# session is the only place it belongs.
urlpatterns = [
    path("cart/", cart_detail, name="detail"),
    path("cart/add/", add_item, name="add"),
    path("cart/update/", update_item, name="update"),
    path("cart/remove/", remove_item, name="remove"),
]
