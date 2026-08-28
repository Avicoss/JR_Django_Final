from typing import TYPE_CHECKING

from django.contrib import admin
from treebeard.admin import TreeAdmin
from treebeard.forms import movenodeform_factory

from catalog.models import Brand, Category, Product, ProductImage, ProductVariant

if TYPE_CHECKING:
    # django-stubs models these classes as generic; the runtime classes are not
    # subscriptable.
    BrandAdminBase = admin.ModelAdmin[Brand]
    ProductAdminBase = admin.ModelAdmin[Product]
    ProductVariantAdminBase = admin.ModelAdmin[ProductVariant]
    ProductVariantInlineBase = admin.TabularInline[ProductVariant, Product]
    ProductImageInlineBase = admin.TabularInline[ProductImage, Product]
else:
    BrandAdminBase = admin.ModelAdmin
    ProductAdminBase = admin.ModelAdmin
    ProductVariantAdminBase = admin.ModelAdmin
    ProductVariantInlineBase = admin.TabularInline
    ProductImageInlineBase = admin.TabularInline


@admin.register(Category)
class CategoryAdmin(TreeAdmin):
    # The move form is what turns the change page into a "put this node here" form and
    # what the drag-and-drop change list posts to.
    form = movenodeform_factory(Category)
    list_display = ("name", "slug", "is_active")
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}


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
    list_filter = ("is_active", "brand")
    search_fields = ("name", "slug")
    list_select_related = ("category", "brand")
    autocomplete_fields = ("category", "brand")
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ("created_at", "updated_at")
    inlines = (ProductVariantInline, ProductImageInline)


@admin.register(ProductVariant)
class ProductVariantAdmin(ProductVariantAdminBase):
    list_display = ("sku", "name", "product", "price", "is_active")
    list_filter = ("is_active",)
    search_fields = ("sku", "name", "product__name")
    list_select_related = ("product",)
    autocomplete_fields = ("product",)
