"""Read-only views into the stock ledger (ADR 0003).

Nothing here writes to StockItem or StockMovement. The counters are moved only by
inventory.services.record_movement, under the row lock it takes, and the ledger itself
is append-only: saving an existing StockMovement raises, and the database refuses the
same UPDATE with a trigger regardless. An admin form that offered to edit either would
be a form whose save is guaranteed to fail, so both models are registered strictly to
be looked at: no add, no change, no delete. Receiving goods and stocktaking get their
own admin surface in a later task, under a different review.
"""

from typing import TYPE_CHECKING

from django.contrib import admin
from django.db.models import F, QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from inventory.models import StockItem, StockMovement

if TYPE_CHECKING:
    # django-stubs models ModelAdmin as generic; the runtime class is not subscriptable.
    StockItemAdminBase = admin.ModelAdmin[StockItem]
    StockMovementAdminBase = admin.ModelAdmin[StockMovement]
    # Exists only in django-stubs, not at runtime -- gettext_lazy's own declared return
    # type, needed here to match SimpleListFilter.lookups's signature exactly.
    from django.utils.functional import _StrPromise
else:
    StockItemAdminBase = admin.ModelAdmin
    StockMovementAdminBase = admin.ModelAdmin


class StockAvailabilityFilter(admin.SimpleListFilter):
    """The two questions a warehouse actually asks when it looks at this list.

    quantity_available is derived on every read rather than stored (ADR 0003), so
    there is no column to filter on directly -- this states both states as conditions
    the database can evaluate over the two counters that do exist.
    """

    title = _("availability")
    parameter_name = "availability"

    def lookups(
        self, request: HttpRequest, model_admin: StockItemAdminBase
    ) -> "list[tuple[str, str | _StrPromise]]":
        return [
            ("out_of_stock", _("Out of stock")),
            ("fully_reserved", _("Everything reserved")),
        ]

    def queryset(self, request: HttpRequest, queryset: QuerySet[StockItem]) -> QuerySet[StockItem]:
        if self.value() == "out_of_stock":
            return queryset.filter(quantity_on_hand=0)
        if self.value() == "fully_reserved":
            return queryset.filter(
                quantity_on_hand__gt=0, quantity_reserved__gte=F("quantity_on_hand")
            )
        return queryset


@admin.register(StockItem)
class StockItemAdmin(StockItemAdminBase):
    """What the shelf holds for one variant, and nowhere to change it from.

    Both counters, and the sku/product columns that are read through them, are shown
    and never edited: they are written only under the row lock record_movement takes,
    and a value entered here would be a number the ledger cannot explain (ADR 0003).
    """

    list_display = (
        "sku",
        "product",
        "quantity_on_hand",
        "quantity_reserved",
        "available",
        "updated_at",
    )
    list_filter = (StockAvailabilityFilter,)
    search_fields = ("variant__sku", "variant__product__name")
    list_select_related = ("variant__product",)

    @admin.display(description=_("SKU"), ordering="variant__sku")
    def sku(self, stock_item: StockItem) -> str:
        return stock_item.variant.sku

    @admin.display(description=_("Product"), ordering="variant__product__name")
    def product(self, stock_item: StockItem) -> str:
        return str(stock_item.variant.product)

    @admin.display(description=_("Available"))
    def available(self, stock_item: StockItem) -> int:
        # A property, not a field (ADR 0003): shown, but there is nothing here to
        # sort or filter the database on.
        return stock_item.quantity_available

    def has_add_permission(self, request: HttpRequest) -> bool:
        # A row typed in here would be a stock position the ledger never produced.
        return False

    def has_change_permission(self, request: HttpRequest, obj: StockItem | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: StockItem | None = None) -> bool:
        return False


@admin.register(StockMovement)
class StockMovementAdmin(StockMovementAdminBase):
    """The ledger itself, one line per event. Append-only, per the module docstring.

    Ordered newest first here, unlike the model's own Meta.ordering = ["id"]. That
    ordering is what a replay depends on -- the total order movements were written
    in -- and changing it would change what every reconciliation reads. A person
    opening this page wants the opposite: the most recent event on top. Overriding
    ordering on the admin, not on the model, gets both without touching the model.
    """

    list_display = ("stock_item", "kind", "quantity", "note", "created_at")
    list_filter = ("kind", "created_at")
    search_fields = ("stock_item__variant__sku",)
    list_select_related = ("stock_item__variant",)
    date_hierarchy = "created_at"
    ordering = ("-id",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: StockMovement | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: StockMovement | None = None) -> bool:
        return False
