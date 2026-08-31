"""Where support looks at what a customer's cart holds, and nothing more.

A cart is a customer's working state, not a record the shop edits (cart.models.Cart's
own docstring): nobody here fixes a quantity, moves a line to another cart or types one
in by hand. The admin exists so that a customer who writes in about their cart can be
looked at without a database client, not so that the cart can be steered.
"""

from typing import TYPE_CHECKING

from django.contrib import admin
from django.db.models import Count, QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from cart.models import Cart, CartItem

if TYPE_CHECKING:
    # django-stubs models these classes as generic; the runtime classes are not
    # subscriptable.
    CartAdminBase = admin.ModelAdmin[Cart]
    CartItemInlineBase = admin.TabularInline[CartItem, Cart]
else:
    CartAdminBase = admin.ModelAdmin
    CartItemInlineBase = admin.TabularInline


class CartItemInline(CartItemInlineBase):
    model = CartItem
    extra = 0
    can_delete = False
    fields = ("variant", "quantity")
    readonly_fields = ("variant", "quantity")

    def has_add_permission(self, request: HttpRequest, obj: Cart | None = None) -> bool:
        return False

    def get_queryset(self, request: HttpRequest) -> QuerySet[CartItem]:
        # Each row's variant column crosses a join to render; without this it is one
        # query per line instead of one for the whole cart.
        return super().get_queryset(request).select_related("variant")


@admin.register(Cart)
class CartAdmin(CartAdminBase):
    list_display = ("owner", "line_count", "updated_at", "abandoned_email_sent_at")
    search_fields = ("customer__email", "token")
    list_select_related = ("customer",)
    inlines = (CartItemInline,)
    # abandoned_email_sent_at and language are here for the same reason the rest of the
    # row is read-only (CartAdmin's own docstring): support looking up whether a
    # customer who wrote in about a nudge email already received one, never a value
    # this page sets. There is no action to clear the marker and send a second one --
    # task 9.3's "one message per cart, ever" is not a preference this admin overrides.
    readonly_fields = (
        "customer",
        "token",
        "language",
        "abandoned_email_sent_at",
        "created_at",
        "updated_at",
    )

    def get_queryset(self, request: HttpRequest) -> QuerySet[Cart]:
        return super().get_queryset(request).annotate(line_count_annotation=Count("items"))

    @admin.display(description=_("Owner"), ordering="customer__email")
    def owner(self, cart: Cart) -> str:
        return cart.customer.email if cart.customer is not None else str(_("Anonymous"))

    @admin.display(description=_("Lines"), ordering="line_count_annotation")
    def line_count(self, cart: Cart) -> int:
        return int(cart.line_count_annotation)  # type: ignore[attr-defined]

    def has_add_permission(self, request: HttpRequest) -> bool:
        # A cart typed in here would hold no customer's actual intention to buy.
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Cart | None = None) -> bool:
        # Abandoned carts are removed by the retention job (cart.tasks), on its own
        # schedule and its own condition; deleting one by hand here is not that job.
        return False
