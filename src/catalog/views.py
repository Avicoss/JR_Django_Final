"""Storefront views for the catalogue."""

from typing import TYPE_CHECKING, Any

from django.db.models import QuerySet
from django.shortcuts import get_object_or_404
from django.views.generic import ListView, TemplateView

from catalog.filters import ProductFilter
from catalog.models import Category, Product
from catalog.selectors import (
    count_active_products,
    list_catalog_products,
    list_child_categories,
    list_filter_categories,
    list_newest_products,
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
else:
    _ProductListView = ListView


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
