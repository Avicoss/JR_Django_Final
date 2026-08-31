"""Storefront views for the catalogue."""

from collections.abc import Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.template.defaultfilters import floatformat
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext
from django.views.generic import DetailView, ListView, TemplateView

from catalog.filters import ProductFilter, SearchProductFilter
from catalog.models import Category, Product, ProductVariant
from catalog.selectors import (
    count_active_products,
    get_storefront_products,
    list_catalog_category_tree,
    list_catalog_products,
    list_child_categories,
    list_newest_products,
    list_search_results,
    list_variants_with_stock,
    search_products,
)
from catalog.seo import breadcrumb_json_ld, product_breadcrumbs, product_json_ld
from core.ratelimit import SearchSuggestionsRateThrottle, is_rate_limited, too_many_requests

# Two full rows at the widest breakpoint. The catalogue listing with its filters and
# pagination is task 2.2; the home page only opens the door to it.
NEWEST_PRODUCTS_ON_HOME = 12

# Divisible by every column count the grid uses (2, 3 and 4), so no page ends on a
# short row.
PRODUCTS_PER_PAGE = 24

# A search box that accepts an unbounded string hands the database an unbounded
# websearch query and the trigram fallback an unbounded comparison for no benefit: no
# product name or description this shop carries is anywhere near this long.
MAX_SEARCH_QUERY_LENGTH = 200

# Small enough to read at a glance in a dropdown, large enough to not feel thin for a
# common brand name.
SEARCH_SUGGESTIONS_LIMIT = 8

# django-stubs types the generic views over the model they list, but Django itself
# implements no __class_getitem__ on them, so the parameter can only be written down
# where the type checker is the only reader.
if TYPE_CHECKING:
    _ProductListView = ListView[Product]
    _ProductDetailView = DetailView[Product]
else:
    _ProductListView = ListView
    _ProductDetailView = DetailView


def _template_names_for_htmx(request: HttpRequest, *, full: str, partial: str) -> list[str]:
    # htmx swaps the results and nothing else, so the whole page would land a second
    # header and footer inside the grid. A history restore is the exception: htmx
    # replaces the whole body from it, and it arrives carrying HX-Request as well.
    is_htmx = request.headers.get("HX-Request") == "true"
    restoring_history = request.headers.get("HX-History-Restore-Request") == "true"
    if is_htmx and not restoring_history:
        return [partial]
    return [full]


def _add_page_range(context: dict[str, Any]) -> None:
    if context["is_paginated"]:
        paginator = context["paginator"]
        context["page_range"] = paginator.get_elided_page_range(context["page_obj"].number)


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
        return _template_names_for_htmx(
            self.request, full=self.template_name, partial=self.partial_template_name
        )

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
        context["category_tree"] = list_catalog_category_tree(self.category)
        if self.category is not None:
            context["child_categories"] = list_child_categories(self.category)
        _add_page_range(context)
        return context

    def _category_from_path(self) -> Category | None:
        slug = self.kwargs.get("slug")
        if slug is None:
            return None
        category: Category = get_object_or_404(Category.objects.active(), slug=slug)
        return category


class SearchResultsView(_ProductListView):
    """Search results, at /search/?q=<term>.

    Reuses the catalogue's filters, sort and pagination wholesale --
    catalog.filters.SearchProductFilter subclasses ProductFilter and
    catalog/partials/product_results.html is the exact partial the catalogue listing
    renders -- so a customer narrowing a search by price or brand gets the identical
    controls the catalogue already gives them, instead of a second implementation to
    keep in step with the first.
    """

    template_name = "catalog/search_results.html"
    partial_template_name = "catalog/partials/product_results.html"
    context_object_name = "products"
    paginate_by = PRODUCTS_PER_PAGE

    def get_queryset(self) -> QuerySet[Product]:
        self.query = self.request.GET.get("q", "").strip()[:MAX_SEARCH_QUERY_LENGTH]
        result = list_search_results(self.query)
        self.is_fallback = result.is_fallback
        # Whether anything matched at all, read before the filters below get a chance to
        # narrow it further -- the empty state has to tell "this search found nothing"
        # apart from "this search found something, but not at this price." A fresh
        # EXISTS query is only needed on the fallback path: is_fallback is False exactly
        # when search_products' own full-text pass already found at least one row.
        self.has_any_matches = not result.is_fallback or result.products.exists()
        self.product_filter = SearchProductFilter(
            self.request.GET, queryset=result.products, is_fallback=result.is_fallback
        )
        filtered: QuerySet[Product] = self.product_filter.qs
        return filtered

    def get_template_names(self) -> list[str]:
        return _template_names_for_htmx(
            self.request, full=self.template_name, partial=self.partial_template_name
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["product_filter"] = self.product_filter
        context["query"] = self.query
        context["is_fallback"] = self.is_fallback
        context["listing_url"] = self.request.path
        # Where the filter form's own "reset" and the empty state's "browse instead"
        # send a customer back to: the search intact, every other filter dropped.
        context["reset_url"] = f"{self.request.path}?{urlencode({'q': self.query})}"
        if not self.query:
            context["empty_heading"] = gettext("Start typing to search the catalogue")
            context["empty_text"] = gettext(
                "Enter a product name, a brand, or a word from its description."
            )
        elif not self.has_any_matches:
            context["empty_heading"] = gettext("Nothing found for “%(query)s”") % {
                "query": self.query
            }
            context["empty_text"] = gettext(
                "Check the spelling, try a shorter word, or browse the catalogue instead."
            )
        if not self.query or not self.has_any_matches:
            context["empty_cta_text"] = gettext("Browse the catalogue")
            context["empty_cta_url"] = reverse("catalog:product-list")
        _add_page_range(context)
        return context


def search_suggestions(request: HttpRequest) -> HttpResponse:
    """A short, ranked list of product names for the search box's dropdown.

    Unannotated on purpose: a name and a link is all a suggestion shows, so it reads
    straight off search_products instead of paying for the price and stock subqueries
    list_search_results adds for the results page.

    Unauthenticated and fired on every keystroke a customer makes, so a cost has to sit
    somewhere between the browser and the database. The rate is settings' rather than
    this module's, counted against the address core.ratelimit resolves for every other
    limit in the project -- the identity is the point, and an endpoint that worked it out
    for itself would count every customer behind a load balancer as one caller.
    """
    if is_rate_limited(request, SearchSuggestionsRateThrottle):
        return too_many_requests(request)
    term = request.GET.get("q", "").strip()[:MAX_SEARCH_QUERY_LENGTH]
    products = list(search_products(term).products[:SEARCH_SUGGESTIONS_LIMIT]) if term else []
    return render(
        request,
        "catalog/partials/search_suggestions.html",
        {"products": products, "query": term},
    )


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
        ancestors = Category.objects.get_ancestors(product.category)
        variants = list(list_variants_with_stock(product))
        selected_variant = _select_variant(variants, self.request.GET.get("variant", ""))
        context["variants"] = variants
        context["selected_variant"] = selected_variant
        if selected_variant is not None:
            context["variant_data"] = _variant_picker_payload(variants, selected_variant)
        # One list, rendered as the visible trail and marked up as a BreadcrumbList.
        # Two lists built from the same data would drift, and structured data that
        # disagrees with what a visitor sees is the kind a search engine penalises.
        breadcrumbs = product_breadcrumbs(product, ancestors)
        context["breadcrumbs"] = breadcrumbs
        context["breadcrumb_json_ld"] = breadcrumb_json_ld(self.request, breadcrumbs)
        context["product_json_ld"] = product_json_ld(self.request, product, variants)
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
