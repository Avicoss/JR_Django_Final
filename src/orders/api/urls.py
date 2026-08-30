from django.urls import path

from orders.api.views import OrderViewSet

app_name = "orders-api"

# Mounted at /api/orders/ in config.urls. The detail route keys on the order's own
# number rather than a router-generated <pk>, matching orders.api.views' reasoning for
# looking orders up by number everywhere in this module.
urlpatterns = [
    path("", OrderViewSet.as_view({"get": "list", "post": "create"}), name="order-list"),
    path(
        "<str:number>/",
        OrderViewSet.as_view(
            {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
        ),
        name="order-detail",
    ),
]
