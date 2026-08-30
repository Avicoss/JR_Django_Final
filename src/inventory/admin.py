"""The stock ledger in the admin: read-only pages, and the two actions that write to it.

Neither registered model can be typed in, changed or deleted. The counters are moved
only by inventory.services.record_movement, under the row lock it takes, and the ledger
itself is append-only: saving an existing StockMovement raises, and the database refuses
the same UPDATE with a trigger regardless. An admin form that offered to edit either
would be a form whose save is guaranteed to fail, so both models are registered strictly
to be looked at: no add, no change, no delete (ADR 0003).

Putting goods on the shelf therefore does not happen on either page. It happens through
StockActionsMixin at the foot of this module, which catalog's ProductVariantAdmin mixes
in, and every write it makes goes through record_movement like every other write in this
project. The actions live on the variant list because that list holds every sellable
unit, including the ones the warehouse has never held and which therefore have no stock
row to appear on the page above -- and a first delivery of a new SKU is exactly that.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

from django import forms
from django.contrib import admin, messages
from django.db.models import F, QuerySet
from django.http import HttpRequest
from django.template.response import TemplateResponse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from catalog.models import ProductVariant
from inventory.forms import ReceiveStockForm, StocktakeForm
from inventory.models import MovementKind, StockItem, StockMovement
from inventory.services import StocktakeBelowReservation, apply_stocktake, record_movement

if TYPE_CHECKING:
    # django-stubs models ModelAdmin as generic; the runtime class is not subscriptable.
    StockItemAdminBase = admin.ModelAdmin[StockItem]
    StockMovementAdminBase = admin.ModelAdmin[StockMovement]
    # The mixin is never registered on its own: object at runtime keeps it out of the
    # way of the ModelAdmin it is mixed in front of, while ModelAdmin here is what lets
    # mypy see message_user, admin_site and opts on self.
    StockActionsMixinBase = admin.ModelAdmin[ProductVariant]
    # Exists only in django-stubs, not at runtime -- gettext_lazy's own declared return
    # type, needed here to match SimpleListFilter.lookups's signature exactly.
    from django.utils.functional import _StrPromise
else:
    StockItemAdminBase = admin.ModelAdmin
    StockMovementAdminBase = admin.ModelAdmin
    StockActionsMixinBase = object

STOCK_ACTION_TEMPLATE = "admin/inventory/stock_action.html"

# Both action names, so that the registration in catalog.admin and the hidden field the
# intermediate page posts back cannot drift apart from the methods: Django raises on a
# name in ModelAdmin.actions it cannot find, which turns a rename into an error at
# startup rather than into an action that quietly stops re-submitting.
RECEIVE_STOCK_ACTION = "receive_stock_for_selected_variants"
STOCKTAKE_ACTION = "record_stocktake_for_selected_variants"

# The submit button on the intermediate page, and what tells the second POST apart from
# the first. The click that opens the form carries the selection and no quantity, so
# binding a form to it would answer with a page of errors nobody has been asked anything
# on yet.
_APPLY = "apply"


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


class StockActionsMixin(StockActionsMixinBase):
    """Receiving a delivery and correcting a count, offered on the list of variants.

    Both actions ask for a right of their own -- declared on StockItem, held by the
    Warehouse and by nobody else -- so mixing them into an admin the catalogue owns
    hands the catalogue nothing. Django filters an action by its own permissions= gate
    before offering it and before running it, and view_productvariant is enough to post
    one, which is what makes this placement work at all.

    Neither action touches quantity_on_hand, quantity_reserved or StockMovement. They
    turn a number typed on the intermediate page into a call to inventory.services and
    print what it answered, the same way orders.admin does with cancel_order.
    """

    def has_receive_stock_permission(self, request: HttpRequest) -> bool:
        return request.user.has_perm("inventory.receive_stockitem")

    def has_stocktake_permission(self, request: HttpRequest) -> bool:
        return request.user.has_perm("inventory.stocktake_stockitem")

    @admin.action(
        description=_("Receive stock for the selected variants"), permissions=["receive_stock"]
    )
    def receive_stock_for_selected_variants(
        self, request: HttpRequest, queryset: QuerySet[ProductVariant]
    ) -> TemplateResponse | None:
        form = ReceiveStockForm(request.POST) if _APPLY in request.POST else ReceiveStockForm()
        if not form.is_valid():
            # An unbound form is invalid as well, which is the first pass through here.
            return self._ask(
                request,
                queryset,
                form,
                RECEIVE_STOCK_ACTION,
                _("Receive stock"),
                _("How many of each selected variant arrived."),
            )

        quantity = form.cleaned_data["quantity"]
        note = form.cleaned_data["note"]
        self._apply_to_every_selected_variant(
            request,
            queryset,
            lambda variant: record_movement(variant, MovementKind.RECEIPT, quantity, note=note),
        )
        return None

    @admin.action(
        description=_("Record a stocktake for the selected variants"), permissions=["stocktake"]
    )
    def record_stocktake_for_selected_variants(
        self, request: HttpRequest, queryset: QuerySet[ProductVariant]
    ) -> TemplateResponse | None:
        form = StocktakeForm(request.POST) if _APPLY in request.POST else StocktakeForm()
        if not form.is_valid():
            return self._ask(
                request,
                queryset,
                form,
                STOCKTAKE_ACTION,
                _("Record a stocktake"),
                _(
                    "How many of each selected variant were counted on the shelf. What is "
                    "recorded is the difference against the ledger, never the count itself."
                ),
            )

        counted_quantity = form.cleaned_data["counted_quantity"]
        note = form.cleaned_data["note"]
        unchanged_count = self._apply_to_every_selected_variant(
            request,
            queryset,
            lambda variant: apply_stocktake(variant, counted_quantity, note=note),
        )
        if unchanged_count:
            self.message_user(
                request,
                ngettext(
                    "%(count)d variant was already at that level, so nothing was recorded.",
                    "%(count)d variants were already at that level, so nothing was recorded.",
                    unchanged_count,
                )
                % {"count": unchanged_count},
            )
        return None

    def _ask(
        self,
        request: HttpRequest,
        queryset: QuerySet[ProductVariant],
        form: forms.Form,
        action_name: str,
        title: "str | _StrPromise",
        prompt: "str | _StrPromise",
    ) -> TemplateResponse:
        """Django's documented intermediate page: the selection goes back in the POST.

        The list is evaluated once and used twice, for the variants shown and for the
        hidden fields that carry them back, so the page costs the one query it looks
        like it costs.
        """
        selected_variants = list(queryset)
        return TemplateResponse(
            request,
            STOCK_ACTION_TEMPLATE,
            {
                **self.admin_site.each_context(request),
                "title": title,
                "prompt": prompt,
                "opts": self.opts,
                "form": form,
                "variants": selected_variants,
                "action_name": action_name,
                "apply_field": _APPLY,
            },
        )

    def _apply_to_every_selected_variant(
        self,
        request: HttpRequest,
        queryset: QuerySet[ProductVariant],
        apply_one: Callable[[ProductVariant], StockMovement | None],
    ) -> int:
        """Apply one movement per selected variant; answer how many recorded nothing.

        Every row is applied in a transaction of its own: record_movement opens one, and
        nothing here wraps the loop in a second, so a row the database refuses leaves
        every other row standing. That is deliberately the opposite of reserve_stock,
        which reserves a whole cart or none of it, and the two differ because the mistake
        differs. A checkout that reserved half a cart has sold goods it cannot deliver.
        A delivery of twenty SKUs with one bad line is nineteen SKUs genuinely on the
        shelf, and throwing those away would put the ledger further from the warehouse
        floor than keeping them. Anything that hoists an atomic() over this loop breaks
        that, and the batch test in inventory/tests is what says so.
        """
        applied_count = 0
        unchanged_count = 0
        refusals: list[StocktakeBelowReservation] = []
        for variant in queryset:
            try:
                if apply_one(variant) is None:
                    unchanged_count += 1
                else:
                    applied_count += 1
            except StocktakeBelowReservation as raised:
                refusals.append(raised)

        self.message_user(
            request,
            ngettext(
                "Stock updated for %(count)d variant.",
                "Stock updated for %(count)d variants.",
                applied_count,
            )
            % {"count": applied_count},
        )
        for refusal in refusals:
            self.message_user(
                request,
                _(
                    "%(sku)s was left alone: %(counted)d counted, but %(reserved)d are already "
                    "reserved for open orders. Release those reservations first."
                )
                % {
                    "sku": refusal.variant_sku,
                    "counted": refusal.counted_quantity,
                    "reserved": refusal.reserved,
                },
                level=messages.ERROR,
            )
        return unchanged_count
