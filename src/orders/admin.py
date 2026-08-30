"""Just enough admin to cancel an order and move it along the state machine.

Cancelling and the two transitions below cover what the warehouse actually needs before
a review can be tested end to end (task 4.3): a delivered order is what turns a purchase
into a right to review, and nothing before this task ever needed to reach that state by
hand. Everything else -- editing an order, filtering the list, printing a manifest -- is
task 6.1.
"""

from typing import TYPE_CHECKING

from django.contrib import admin, messages
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django_fsm import ConcurrentTransition, TransitionNotAllowed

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
    actions = (
        "cancel_selected_orders",
        "mark_selected_orders_shipped",
        "mark_selected_orders_delivered",
    )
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

    def has_cancel_permission(self, request: HttpRequest) -> bool:
        """What gates the cancel action, named by its permissions=["cancel"] below.

        A right of its own rather than change_order, because the status field is
        protected (ADR 0010) and the three actions on this page are the only way an
        order moves at all: change_order would be one grant covering both ends of the
        state machine, and support would get the warehouse's edges with it.
        """
        return request.user.has_perm("orders.cancel_order")

    def has_fulfil_permission(self, request: HttpRequest) -> bool:
        return request.user.has_perm("orders.fulfil_order")

    @admin.action(
        description=_("Cancel the selected orders and release their stock"),
        permissions=["cancel"],
    )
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

    @admin.action(description=_("Mark the selected orders as shipped"), permissions=["fulfil"])
    def mark_selected_orders_shipped(self, request: HttpRequest, queryset: QuerySet[Order]) -> None:
        self._advance_selected(request, queryset, "mark_shipped")

    @admin.action(description=_("Mark the selected orders as delivered"), permissions=["fulfil"])
    def mark_selected_orders_delivered(
        self, request: HttpRequest, queryset: QuerySet[Order]
    ) -> None:
        self._advance_selected(request, queryset, "mark_delivered")

    def _advance_selected(
        self, request: HttpRequest, queryset: QuerySet[Order], transition_name: str
    ) -> None:
        """Move every selected order across one edge of the state machine, or leave it.

        Identifiers rather than the loaded rows, the same reason cancel_selected_orders
        reads them again: the list was drawn some time before the button was pressed,
        and an order that has since moved on its own answers "no" here, not a crash.
        """
        order_ids = list(queryset.values_list("pk", flat=True))
        moved_count = sum(_advance_order(order_id, transition_name) for order_id in order_ids)
        untouched_count = len(order_ids) - moved_count
        self.message_user(
            request,
            ngettext("%(count)d order updated.", "%(count)d orders updated.", moved_count)
            % {"count": moved_count},
        )
        if untouched_count:
            self.message_user(
                request,
                ngettext(
                    "%(count)d order was left alone: it is not in a state this action "
                    "can move it from.",
                    "%(count)d orders were left alone: they are not in a state this "
                    "action can move them from.",
                    untouched_count,
                )
                % {"count": untouched_count},
                level=messages.WARNING,
            )


def _advance_order(order_id: int, transition_name: str) -> bool:
    """Call one no-argument transition method on one order, inside its own transaction.

    True if this call is the one that moved it. Mirrors orders.services._cancel_and_release's
    shape: the order is read fresh rather than trusted from the admin's queryset, so a
    transition somebody else's click already made land -- or a status this edge does not
    start from -- is TransitionNotAllowed, and a transition raced by another request at
    the same instant is ConcurrentTransition (ADR 0010). Both are an ordinary "no", not a
    reason to fail the rest of the selection.
    """
    try:
        with transaction.atomic():
            order = Order.objects.get(pk=order_id)
            getattr(order, transition_name)()
            order.save(update_fields=["status", "updated_at"])
    except (TransitionNotAllowed, ConcurrentTransition):
        return False
    return True
