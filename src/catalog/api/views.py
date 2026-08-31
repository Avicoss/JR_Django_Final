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

Composing ProductFilter by hand means it is never declared as this view's
filterset_class, so DjangoFilterBackend has nothing to introspect for a schema and
contributes no query parameters on its own -- _LIST_PARAMETERS is what documents them.
"""

from django.db.models import QuerySet
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework.permissions import AllowAny
from rest_framework.viewsets import ReadOnlyModelViewSet

from catalog.api.serializers import ProductDetailSerializer, ProductListSerializer
from catalog.filters import RELEVANCE_SORT, SEARCH_SORT_CHOICES, ProductFilter, SearchProductFilter
from catalog.models import Product
from catalog.selectors import get_storefront_products, list_catalog_products, list_search_results

# Matches catalog.views.MAX_SEARCH_QUERY_LENGTH. Not imported from there: catalog.views
# is a storefront module and this one has no other reason to depend on it.
MAX_SEARCH_QUERY_LENGTH = 200

# The query parameter a search term arrives under. "q" is what the storefront's own
# address bar carries (/search/?q=...); reusing the name means one convention across
# both clients instead of two spellings of the same idea.
SEARCH_PARAM = "q"

# Every sort key either filter set accepts. SEARCH_SORT_CHOICES already is that union --
# relevance, then ProductFilter's own four -- so this is read off it rather than
# maintained a second time.
_SORT_KEYS = [key for key, _label in SEARCH_SORT_CHOICES]

_LIST_PARAMETERS = [
    OpenApiParameter(
        name=SEARCH_PARAM,
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        description=(
            "A search term matched against the product's name and description, "
            "switching the listing from browsing to search -- which is what turns on "
            f'the "{RELEVANCE_SORT}" sort key below. Silently truncated to '
            f"{MAX_SEARCH_QUERY_LENGTH} characters; the API does not report the cut."
        ),
    ),
    OpenApiParameter(
        name="sort",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        enum=_SORT_KEYS,
        description=(
            f'"{RELEVANCE_SORT}" is valid only together with `{SEARCH_PARAM}`, and is '
            f"the default sort once `{SEARCH_PARAM}` is given; without it the default "
            'is "newest". The remaining keys -- newest, price_asc, price_desc, popular '
            "-- apply either way."
        ),
    ),
    OpenApiParameter(
        name="price_min",
        type=OpenApiTypes.NUMBER,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Keep only products whose lowest active variant price is at least this.",
    ),
    OpenApiParameter(
        name="price_max",
        type=OpenApiTypes.NUMBER,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Keep only products whose lowest active variant price is at most this.",
    ),
    OpenApiParameter(
        name="brand",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        many=True,
        explode=True,
        description=(
            "A brand's slug. Repeat the parameter for more than one; a product is kept "
            "if its brand is any of the given slugs."
        ),
    ),
    OpenApiParameter(
        name="in_stock",
        type=OpenApiTypes.BOOL,
        location=OpenApiParameter.QUERY,
        required=False,
        description="When true, keep only products with at least one variant in stock.",
    ),
]


@extend_schema_view(list=extend_schema(parameters=_LIST_PARAMETERS))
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
