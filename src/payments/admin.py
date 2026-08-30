from typing import TYPE_CHECKING

from django.contrib import admin
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from payments.models import Payment, Refund, UnmatchedNotification

if TYPE_CHECKING:
    # django-stubs models ModelAdmin as generic; the runtime class is not subscriptable.
    PaymentAdminBase = admin.ModelAdmin[Payment]
    RefundAdminBase = admin.ModelAdmin[Refund]
    UnmatchedAdminBase = admin.ModelAdmin[UnmatchedNotification]
else:
    PaymentAdminBase = admin.ModelAdmin
    RefundAdminBase = admin.ModelAdmin
    UnmatchedAdminBase = admin.ModelAdmin


@admin.register(Payment)
class PaymentAdmin(PaymentAdminBase):
    """Where a payment that does not match its order is meant to be impossible to miss.

    A successful payment against an order that was cancelled while the customer was
    paying, or against one that had already been paid, is money the shop is holding for
    something it did not sell. Nothing decides what to do about that automatically --
    refunding is a decision about money and needs a policy, not a guess (task 3.7) -- so
    the whole of the mechanism is that the row says so, sorts to the top and has a filter
    of its own.
    """

    list_display = (
        "provider_payment_id",
        "order",
        "order_status",
        "status",
        "amount",
        "currency",
        "needs_manual_review",
        "created_at",
    )
    list_filter = ("needs_manual_review", "status", "created_at")
    # Ahead of the date, so that a discrepancy nobody has looked at yet is the first
    # thing on the page however long ago it happened.
    ordering = ("-needs_manual_review", "-created_at")
    search_fields = ("provider_payment_id", "provider_event_id", "order__number")
    list_select_related = ("order",)
    date_hierarchy = "created_at"
    # A payment is the shop's record of what a gateway said. Editing one would be
    # editing the past, so the only field left writable is the flag, which is cleared by
    # whoever settled what it was raised about.
    readonly_fields = (
        "order",
        "status",
        "amount",
        "currency",
        "provider_payment_id",
        "provider_event_id",
        "confirmation_email_sent_at",
        "created_at",
        "updated_at",
    )

    @admin.display(description=_("Order status"), ordering="order__status")
    def order_status(self, payment: Payment) -> str:
        return payment.order.get_status_display()

    def has_add_permission(self, request: HttpRequest) -> bool:
        # A payment is written by the webhook, in the transaction that acts on it. One
        # typed in here would be a record of money nobody received.
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Payment | None = None) -> bool:
        return False


@admin.register(UnmatchedNotification)
class UnmatchedNotificationAdmin(UnmatchedAdminBase):
    """Money the gateway reported that fits nothing this shop sold.

    Either somebody is paying against an order number that has never existed here, or
    the two sides disagree about what an order costs. The first is potentially somebody
    else's money sitting with the gateway under this shop's account; the second is a
    figure that has to be reconciled before anybody trusts either system. Both need a
    person, and neither can be resolved by the sender trying again.
    """

    list_display = (
        "provider_event_id",
        "order_number",
        "reason",
        "amount",
        "currency",
        "is_successful",
        "created_at",
    )
    list_filter = ("reason", "is_successful", "created_at")
    search_fields = ("provider_event_id", "provider_payment_id", "order_number")
    date_hierarchy = "created_at"
    readonly_fields = (
        "provider_event_id",
        "provider_payment_id",
        "order_number",
        "amount",
        "currency",
        "is_successful",
        "reason",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    # Deleting one is allowed, unlike a payment: this is a message the shop could not
    # act on rather than a record of its own trade, and somebody who has settled it has
    # nothing left to keep. If the gateway is still sending it, it comes back -- which
    # is the answer, not a loss.


@admin.register(Refund)
class RefundAdmin(RefundAdminBase):
    """The shop's record of money it sent back, one row per payment it belongs to.

    Read-only throughout. A refund is written by the consumer that asked the gateway for
    it, in the transaction that received the answer, and a row typed in here would be a
    record of money nobody returned. A refund that never happened is not the absence of a
    row either: it is a payment flagged for review on the page above.
    """

    list_display = (
        "provider_refund_id",
        "order_number",
        "amount",
        "currency",
        "created_at",
    )
    list_filter = ("currency", "created_at")
    search_fields = ("provider_refund_id", "payment__provider_payment_id", "payment__order__number")
    list_select_related = ("payment__order",)
    date_hierarchy = "created_at"
    readonly_fields = (
        "payment",
        "amount",
        "currency",
        "provider_refund_id",
        "confirmation_email_sent_at",
        "created_at",
        "updated_at",
    )

    @admin.display(description=_("Order number"), ordering="payment__order__number")
    def order_number(self, refund: Refund) -> str:
        return refund.payment.order.number

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Refund | None = None) -> bool:
        return False
