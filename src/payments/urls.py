from django.urls import path

from payments.views import pay_order

app_name = "payments"

# Under the order's own address because that is what the customer is looking at when
# they press it. The webhook is not here: a gateway posts to one fixed address with no
# language prefix, so config.urls mounts it outside i18n_patterns.
urlpatterns = [
    path("orders/<str:number>/pay/", pay_order, name="pay"),
]
