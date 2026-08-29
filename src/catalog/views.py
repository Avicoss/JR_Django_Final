"""Storefront views for the catalogue."""

from collections.abc import Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from django.db.models import QuerySet
from django.shortcuts import get_object_or_404
from django.template.defaultfilters import floatformat
from django.utils.translation import gettext
from django.views.generic import DetailView, ListView, TemplateView

from catalog.filters import ProductFilter
from catalog.models import Category, Product, ProductVariant
from catalog.selectors import (
    count_active_products,
    get_storefront_products,
    list_catalog_products,
    list_child_categories,
    list_filter_categories,
    list_newest_products,
    list_variants_with_stock,
)

# Two full rows at the widest breakpoint. The catalogue listing with its filters and
# pagination is task 2.2; the home page only opens the door to it.
NEWEST_PRODUCTS_ON_HOME = 12

# Divisible by every column count the grid uses (2, 3 and 4), so no page ends on a
# short row.
PRODUCTS_PER_PAGE = 24

# django-stubs types the generic views over the model they list, but Django itself
# implements no __class_getitem__ on them, so the parameter can only be written down
# where the type checker is the only reader.
if TYPE_CHECKING:
    _ProductListView = ListView[Product]
    _ProductDetailView = DetailView[Product]
else:
    _ProductListView = ListView
    _ProductDetailView = DetailView


class HomeView(TemplateView):
    template_name = "home.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["products"] = list_newest_products(NEWEST_PRODUCTS_ON_HOME)
        context["product_count"] = count_active_products()
        return context


class ProductListView(_ProductListView):
    """The catalogue, at /products/ and again under /category/<slug>/.

    The category has a path of its own rather than a query parameter because that is the
    address a search engine indexes and the one the site navigation points at. Both
    addresses render the same listing, filters and pagination included.
    """

    template_name = "catalog/product_list.html"
    partial_template_name = "catalog/partials/product_results.html"
    context_object_name = "products"
    paginate_by = PRODUCTS_PER_PAGE

    def get_queryset(self) -> QuerySet[Product]:
        self.category = self._category_from_path()
        self.product_filter = ProductFilter(
            self.request.GET, queryset=list_catalog_products(self.category)
        )
        filtered: QuerySet[Product] = self.product_filter.qs
        return filtered

    def get_template_names(self) -> list[str]:
        # htmx swaps the results and nothing else, so the whole page would land a second
        # header and footer inside the grid. A history restore is the exception: htmx
        # replaces the whole body from it, and it arrives carrying HX-Request as well.
        is_htmx = self.request.headers.get("HX-Request") == "true"
        restoring_history = self.request.headers.get("HX-History-Restore-Request") == "true"
        if is_htmx and not restoring_history:
            return [self.partial_template_name]
        return [self.template_name]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["product_filter"] = self.product_filter
        context["category"] = self.category
        # The address the form posts to and the "clear filters" link returns to: the
        # listing without a query string, whichever of the two routes we arrived by.
        context["listing_url"] = self.request.path
        # The whole tree, so that the sidebar can offer every branch at once. The header
        # navigation only carries the roots, and a customer standing on a leaf otherwise
        # has no way down to its neighbours.
        context["filter_categories"] = list_filter_categories()
        if self.category is not None:
            context["child_categories"] = list_child_categories(self.category)
        if context["is_paginated"]:
            paginator = context["paginator"]
            context["page_range"] = paginator.get_elided_page_range(context["page_obj"].number)
        return context

    def _category_from_path(self) -> Category | None:
        slug = self.kwargs.get("slug")
        if slug is None:
            return None
        category: Category = get_object_or_404(Category.objects.active(), slug=slug)
        return category


class ProductDetailView(_ProductDetailView):
    """The product page, at /product/<slug>/.

    The slug is one per product across every language (ADR 0009 leaves the product a
    single row), so the address stays the same however a customer arrives at it.
    """

    template_name = "catalog/product_detail.html"
    context_object_name = "product"

    def get_queryset(self) -> QuerySet[Product]:
        return get_storefront_products()

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        product: Product = self.object
        # A single query over the materialized path -- root to parent, ascending order
        # already applied -- which is the reason treebeard is the tree implementation.
        context["breadcrumb_ancestors"] = Category.objects.get_ancestors(product.category)
        variants = list(list_variants_with_stock(product))
        selected_variant = _select_variant(variants, self.request.GET.get("variant", ""))
        context["variants"] = variants
        context["selected_variant"] = selected_variant
        if selected_variant is not None:
            context["variant_data"] = _variant_picker_payload(variants, selected_variant)
        return context


def _select_variant(
    variants: Sequence[ProductVariant], requested_sku: str
) -> ProductVariant | None:
    """The variant ?variant= asks for, or a reasonable default when it does not apply.

    A SKU that does not belong to this product's active variants -- someone else's SKU,
    a typo, a retired one -- is not an error a customer caused: the page just falls back
    to the default instead of raising. The default itself prefers a variant still on the
    shelf, so the price a customer first sees is one they can actually buy.
    """
    if requested_sku:
        for variant in variants:
            if variant.sku == requested_sku:
                return variant
    for variant in variants:
        # quantity_available is annotated onto the queryset in
        # catalog.selectors.list_variants_with_stock, not a field mypy can see on
        # the model itself.
        if variant.quantity_available > 0:  # type: ignore[attr-defined]
            return variant
    return variants[0] if variants else None


def _variant_picker_payload(
    variants: Sequence[ProductVariant], selected: ProductVariant
) -> dict[str, Any]:
    """The data island Alpine reads to switch variant without a round trip (ADR 0011).

    Every label in it is translated here, server-side, in the language the request
    already carries -- the client only ever picks between strings the server produced,
    never composes one.
    """
    return {
        "selected_sku": selected.sku,
        "variants": [_variant_option(variant) for variant in variants],
    }


def _variant_option(variant: ProductVariant) -> dict[str, str | bool]:
    # See the note in _select_variant: annotated by the selector, not a model field.
    in_stock = variant.quantity_available > 0  # type: ignore[attr-defined]
    return {
        "sku": variant.sku,
        "price_label": _price_label(variant.price),
        "in_stock": in_stock,
        "stock_label": gettext("In stock") if in_stock else gettext("Out of stock"),
    }


def _price_label(price: Decimal) -> str:
    # Matches partials/product_card.html's "{{ price|floatformat:'0g' }}&nbsp;&#8372;",
    # built with the same filter so the two never drift apart.
    return f"{floatformat(price, '0g')}\xa0₴"
