"""GET /api/products/ and /api/products/<id>/: the catalogue, read-only.

Both actions read through catalog.selectors, the exact queries catalog.views'
ProductListView, SearchResultsView and ProductDetailView build from. Filtering, sorting
and search are catalog.filters.ProductFilter and SearchProductFilter, unmodified --
composed by hand in get_queryset() the same way catalog.views.ProductListView and
SearchResultsView build them, because which filter set applies depends on whether a
search term was given, and that decision belongs to this view and not to a generic
filter backend that cannot see it.

Public and read-only: the catalogue is not account data, so it is served without
authentication, the same as the storefront's catalogue pages.
"""

from django.db.models import QuerySet
from rest_framework.permissions import AllowAny
from rest_framework.viewsets import ReadOnlyModelViewSet

from catalog.api.serializers import ProductDetailSerializer, ProductListSerializer
from catalog.filters import ProductFilter, SearchProductFilter
from catalog.models import Product
from catalog.selectors import get_storefront_products, list_catalog_products, list_search_results

# Matches catalog.views.MAX_SEARCH_QUERY_LENGTH. Not imported from there: catalog.views
# is a storefront module and this one has no other reason to depend on it.
MAX_SEARCH_QUERY_LENGTH = 200

# The query parameter a search term arrives under. "q" is what the storefront's own
# address bar carries (/search/?q=...); reusing the name means one convention across
# both clients instead of two spellings of the same idea.
SEARCH_PARAM = "q"


class ProductViewSet(ReadOnlyModelViewSet[Product]):
    permission_classes = [AllowAny]

    def get_serializer_class(self) -> type[ProductDetailSerializer | ProductListSerializer]:
        return ProductDetailSerializer if self.action == "retrieve" else ProductListSerializer

    def get_queryset(self) -> QuerySet[Product]:
        if self.action != "list":
            products: QuerySet[Product] = get_storefront_products()
            return products
        term = self.request.query_params.get(SEARCH_PARAM, "").strip()[:MAX_SEARCH_QUERY_LENGTH]
        if not term:
            filtered: QuerySet[Product] = ProductFilter(
                self.request.query_params, queryset=list_catalog_products()
            ).qs
            return filtered
        result = list_search_results(term)
        searched: QuerySet[Product] = SearchProductFilter(
            self.request.query_params, queryset=result.products, is_fallback=result.is_fallback
        ).qs
        return searched
