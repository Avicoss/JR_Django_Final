from django.urls import path

from orders.views import checkout, order_detail

app_name = "orders"

# The order is addressed by its number and not by its primary key. The number is what a
# customer reads out to support, it publishes no count of the shop's orders, and it is
# fifty random bits rather than an integer somebody can walk.
urlpatterns = [
    path("checkout/", checkout, name="checkout"),
    path("orders/<str:number>/", order_detail, name="detail"),
]
