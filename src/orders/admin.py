"""Just enough admin to cancel an order. The rest of order administration is task 6.1."""

from typing import TYPE_CHECKING

from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from orders.models import Order, OrderItem
from orders.services import cancel_order

if TYPE_CHECKING:
    # django-stubs models ModelAdmin as generic; the runtime class is not subscriptable.
    OrderAdminBase = admin.ModelAdmin[Order]
    OrderItemInlineBase = admin.TabularInline[OrderItem, Order]
else:
    OrderAdminBase = admin.ModelAdmin
    OrderItemInlineBase = admin.TabularInline


class OrderItemInline(OrderItemInlineBase):
    model = OrderItem
    extra = 0
    can_delete = False
    # An order's lines are what was bought. Editing one here would change the shop's
    # record of a sale without touching the stock that was reserved against it.
    readonly_fields = (
        "variant",
        "quantity",
        "unit_price",
        "product_name",
        "variant_name",
        "variant_sku",
    )

    def has_add_permission(self, request: HttpRequest, obj: Order | None = None) -> bool:
        return False


@admin.register(Order)
class OrderAdmin(OrderAdminBase):
    """Where an order is looked up and, when it has to be, cancelled.

    Cancelling from here is the shop's own decision and reaches further than the
    customer's: a paid order may be taken back too, and the money goes with it. Nothing
    about that happens on this page -- the action calls orders.services.cancel_order and
    prints what it answered, because the transaction that releases stock, ends the order
    and queues the refund is the same one whatever pressed the button.
    """

    list_display = ("number", "customer", "status", "total_price", "currency", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("number", "contact_email", "recipient_name")
    list_select_related = ("customer",)
    date_hierarchy = "created_at"
    inlines = (OrderItemInline,)
    actions = ("cancel_selected_orders",)
    # Everything an order records about a sale that has already happened. status is here
    # for a second reason as well: the field is protected (ADR 0010), so the only way out
    # of one state is a transition method, and a form that offered a dropdown would raise
    # rather than save. The delivery address stays writable, because correcting a street
    # somebody mistyped before the parcel leaves is ordinary work.
    readonly_fields = (
        "number",
        "idempotency_key",
        "customer",
        "status",
        "items_subtotal",
        "shipping_cost",
        "shipping_method_name",
        "discount_amount",
        "total_price",
        "currency",
        "language",
        "confirmation_email_sent_at",
        "admin_notification_sent_at",
        "cancellation_email_sent_at",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        # An order typed in here would hold no stock reservation, so the shop would have
        # promised goods the warehouse has not set aside. Orders come from the checkout.
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Order | None = None) -> bool:
        # An order is the shop's record of a sale, and a cancelled one still is.
        return False

    @admin.action(description=_("Cancel the selected orders and release their stock"))
    def cancel_selected_orders(self, request: HttpRequest, queryset: QuerySet[Order]) -> None:
        # Identifiers rather than the loaded rows: cancel_order reads each order again
        # inside its own transaction, because between this list being drawn and the
        # button being pressed the order may have been paid, shipped or already cancelled.
        cancelled_count = sum(
            cancel_order(order_id) for order_id in queryset.values_list("pk", flat=True)
        )
        untouched_count = queryset.count() - cancelled_count
        self.message_user(
            request,
            ngettext("%(count)d order cancelled.", "%(count)d orders cancelled.", cancelled_count)
            % {"count": cancelled_count},
        )
        if untouched_count:
            self.message_user(
                request,
                ngettext(
                    "%(count)d order was left alone: it is already cancelled, or too far "
                    "along to cancel.",
                    "%(count)d orders were left alone: they are already cancelled, or too "
                    "far along to cancel.",
                    untouched_count,
                )
                % {"count": untouched_count},
                level=messages.WARNING,
            )
