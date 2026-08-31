"""Where a campaign is set up, and where the shop reads back who spent it.

Two pages rather than one list with an inline. A code's redemptions are bounded by its
own usage limit and nothing else, so a campaign of ten thousand uses would print ten
thousand rows into the form that edits it; a change list of its own paginates, filters
by code and answers "who used this" without loading the campaign at all.
"""

from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib import admin
from django.db.models import Count, Q, QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from promotions.models import DiscountCode, DiscountRedemption

if TYPE_CHECKING:
    # django-stubs models ModelAdmin and ModelForm as generic; neither runtime class is
    # subscriptable, so the parameter can only be written where the type checker is the
    # only reader -- the same shape orders.forms and catalog.views use.
    DiscountCodeAdminBase = admin.ModelAdmin[DiscountCode]
    DiscountRedemptionAdminBase = admin.ModelAdmin[DiscountRedemption]
    DiscountCodeForm = forms.ModelForm[DiscountCode]
else:
    DiscountCodeAdminBase = admin.ModelAdmin
    DiscountRedemptionAdminBase = admin.ModelAdmin
    DiscountCodeForm = forms.ModelForm

# Said where the decision is actually made. core.ratelimit.CheckoutTotalsRateThrottle
# bounds how fast a code space can be walked and cannot do more than that: the discount
# is the signal, so a checkout that told an attacker nothing about the code they typed
# would tell a customer nothing about the code they were given. Which leaves the code
# itself, and whoever types it into this field is the only one who can make it
# unguessable.
_CODE_HELP = {
    "code": _(
        "Read out over the phone and printed on leaflets, so keep it short and "
        "unambiguous. A campaign meant for one mailing list rather than for everybody "
        "needs a code nobody can arrive at by guessing: add a few random characters, "
        "because a checkout will tell anyone who types it what it is worth."
    )
}


@admin.register(DiscountCode)
class DiscountCodeAdmin(DiscountCodeAdminBase):
    """Setting up a campaign: what it takes off, when it runs, and how far it goes."""

    list_display = (
        "code",
        "value",
        "valid_from",
        "valid_until",
        "minimum_order_value",
        "uses_taken",
        "usage_limit",
        "per_customer_limit",
    )
    list_filter = ("valid_from", "valid_until")
    search_fields = ("code",)
    ordering = ("-valid_from",)
    readonly_fields = ("created_at", "updated_at")

    def get_form(
        self,
        request: HttpRequest,
        obj: DiscountCode | None = None,
        change: bool = False,
        **kwargs: Any,
    ) -> type[DiscountCodeForm]:
        form: type[DiscountCodeForm] = super().get_form(
            request, obj, change=change, help_texts=_CODE_HELP, **kwargs
        )
        return form

    def get_queryset(self, request: HttpRequest) -> QuerySet[DiscountCode]:
        # Annotated rather than counted per row: uses_taken is on every line of this
        # change list, and reading it through the related manager would be one query per
        # campaign. The filter matches promotions.services exactly -- a released
        # redemption is not a use taken, because the order it belonged to was cancelled.
        return (
            super()
            .get_queryset(request)
            .annotate(
                uses_taken_annotation=Count(
                    "redemptions", filter=Q(redemptions__released_at__isnull=True)
                )
            )
        )

    @admin.display(description=_("takes off"))
    def value(self, discount_code: DiscountCode) -> str:
        """The one column a person reads first, out of the two the campaign may use."""
        if discount_code.percent_off is not None:
            return f"{discount_code.percent_off}%"
        return str(discount_code.amount_off)

    @admin.display(description=_("used"), ordering="uses_taken_annotation")
    def uses_taken(self, discount_code: DiscountCode) -> int:
        # django-stubs cannot see an attribute the queryset annotated on.
        return int(discount_code.uses_taken_annotation)  # type: ignore[attr-defined]


@admin.register(DiscountRedemption)
class DiscountRedemptionAdmin(DiscountRedemptionAdminBase):
    """Who spent which code, on which order, and whether a cancellation gave it back.

    Read-only for everybody, superusers included, for the reason the stock ledger is
    (ADR 0003): this is the shop's record of money it gave away, and correcting it by
    hand would leave a campaign's remaining uses saying something the orders do not.
    A use comes back by cancelling the order that took it, which is the only event that
    means it.
    """

    list_display = ("discount_code", "order", "customer", "created_at", "released_at")
    list_filter = ("discount_code", ("released_at", admin.EmptyFieldListFilter))
    search_fields = ("discount_code__code", "order__number", "customer__email")
    list_select_related = ("discount_code", "order", "customer")
    ordering = ("-created_at",)
    readonly_fields = ("discount_code", "order", "customer", "created_at", "released_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: DiscountRedemption | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: DiscountRedemption | None = None
    ) -> bool:
        return False
