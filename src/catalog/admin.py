from typing import TYPE_CHECKING

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from modeltranslation.admin import TabbedTranslationAdmin, TranslationTabularInline
from treebeard.admin import TreeAdmin
from treebeard.forms import movenodeform_factory

from catalog.models import Brand, Category, Product, ProductImage, ProductVariant
from inventory.admin import RECEIVE_STOCK_ACTION, STOCKTAKE_ACTION, StockActionsMixin

if TYPE_CHECKING:
    # django-stubs models these classes as generic; the runtime classes are not
    # subscriptable.
    BrandAdminBase = admin.ModelAdmin[Brand]
    CategoryAdminBase = TabbedTranslationAdmin[Category]
    ProductAdminBase = TabbedTranslationAdmin[Product]
    ProductVariantAdminBase = TabbedTranslationAdmin[ProductVariant]
    ProductVariantInlineBase = TranslationTabularInline[ProductVariant, Product]
    ProductImageInlineBase = TranslationTabularInline[ProductImage, Product]
else:
    BrandAdminBase = admin.ModelAdmin
    CategoryAdminBase = TabbedTranslationAdmin
    ProductAdminBase = TabbedTranslationAdmin
    ProductVariantAdminBase = TabbedTranslationAdmin
    ProductVariantInlineBase = TranslationTabularInline
    ProductImageInlineBase = TranslationTabularInline


# The translation admin has to come first so that its form and fieldset handling wins
# over the plain ModelAdmin behind TreeAdmin; TreeAdmin keeps the change list template,
# the move/ endpoint and the drag-and-drop media, which sit on the parts it does not
# touch.
@admin.register(Category)
class CategoryAdmin(CategoryAdminBase, TreeAdmin):
    # The move form is what turns the change page into a "put this node here" form and
    # what the drag-and-drop change list posts to.
    form = movenodeform_factory(Category)
    list_display = ("name", "slug", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name", "slug")
    # The slug is one value for all three languages (ADR 0005), so it is filled from one
    # named column rather than from whichever language the editor happens to be in.
    prepopulated_fields = {"slug": ("name_uk",)}


@admin.register(Brand)
class BrandAdmin(BrandAdminBase):
    list_display = ("name", "slug", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}


class ProductVariantInline(ProductVariantInlineBase):
    model = ProductVariant
    extra = 1
    fields = ("sku", "name", "price", "attributes", "is_active")


class ProductImageInline(ProductImageInlineBase):
    model = ProductImage
    extra = 1
    fields = ("image", "alt_text", "sort_order")


@admin.register(Product)
class ProductAdmin(ProductAdminBase):
    list_display = ("name", "category", "brand", "is_active", "updated_at")
    list_filter = ("is_active", "category", "brand")
    search_fields = ("name", "slug")
    list_select_related = ("category", "brand")
    autocomplete_fields = ("category", "brand")
    prepopulated_fields = {"slug": ("name_uk",)}
    readonly_fields = ("created_at", "updated_at")
    inlines = (ProductVariantInline, ProductImageInline)
    actions = ("activate_selected_products", "deactivate_selected_products")

    # change_product, which whoever may edit a product already holds: taking a product
    # off the shop and putting it back is the same field they can already tick on the
    # change page, done to a hundred rows at once. A right of its own would be a right
    # nobody is missing.
    @admin.action(description=_("Activate the selected products"), permissions=["change"])
    def activate_selected_products(self, request: HttpRequest, queryset: QuerySet[Product]) -> None:
        self._set_visibility(request, queryset, is_active=True)

    @admin.action(description=_("Deactivate the selected products"), permissions=["change"])
    def deactivate_selected_products(
        self, request: HttpRequest, queryset: QuerySet[Product]
    ) -> None:
        self._set_visibility(request, queryset, is_active=False)

    def _set_visibility(
        self, request: HttpRequest, queryset: QuerySet[Product], *, is_active: bool
    ) -> None:
        # One UPDATE rather than a save() per row: is_active is a plain column, nothing
        # in this app hooks a product's save, and the search documents are built from
        # name and description, which this does not touch. updated_at is written by hand
        # because auto_now belongs to save() and never fires on a queryset update, and
        # the column above it in list_display would otherwise report the wrong day.
        updated_count = queryset.update(is_active=is_active, updated_at=timezone.now())
        self.message_user(
            request,
            ngettext("%(count)d product updated.", "%(count)d products updated.", updated_count)
            % {"count": updated_count},
        )


@admin.register(ProductVariant)
class ProductVariantAdmin(StockActionsMixin, ProductVariantAdminBase):
    list_display = ("sku", "name", "product", "price", "is_active")
    list_filter = ("is_active", "product")
    search_fields = ("sku", "name", "product__name")
    list_select_related = ("product",)
    autocomplete_fields = ("product",)
    # The warehouse's two stock actions, offered on the catalogue's own list of variants
    # because it is the only list that holds a variant with no stock row behind it yet,
    # which is what a first delivery of a new SKU is. Both ask for a right the catalogue
    # does not hold, so this widens nothing -- see inventory.admin.StockActionsMixin.
    actions = (RECEIVE_STOCK_ACTION, STOCKTAKE_ACTION)
