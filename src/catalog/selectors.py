"""Read queries over the catalogue."""

from django.conf import settings
from django.contrib.postgres.search import SearchQuery, SearchRank, TrigramWordSimilarity
from django.db.models import Exists, F, Max, Min, OuterRef, Q, QuerySet, Value
from django.utils.translation import get_language

from catalog.models import SEARCH_CONFIGS, Category, ImmutableUnaccent, Product, ProductVariant


def search_products(term: str) -> QuerySet[Product]:
    """Active products matching `term` in the active language, best match first.

    Two passes, never mixed. The full-text pass ranks name above description and is the
    only one that runs when it finds anything; trigram matching on the name is the
    fallback for a misspelling, and folding it into the first pass would push rows that
    merely look like the term in among rows that actually contain it.
    """
    term = term.strip()
    if not term:
        return Product.objects.none()

    language = get_language() or ""
    if language not in SEARCH_CONFIGS:
        language = settings.MODELTRANSLATION_DEFAULT_LANGUAGE

    query = SearchQuery(
        ImmutableUnaccent(Value(term)), config=SEARCH_CONFIGS[language], search_type="websearch"
    )
    # The vectors are an index payload, not content: nothing renders them, and three
    # tsvectors of a full description per row is the largest thing on the wire otherwise.
    products: QuerySet[Product] = Product.objects.active().defer(
        "search_vector_uk", "search_vector_ru", "search_vector_en"
    )

    vector_field = f"search_vector_{language}"
    matches = (
        products.filter(**{vector_field: query})
        .annotate(rank=SearchRank(F(vector_field), query))
        .order_by("-rank", "id")
    )
    if matches.exists():
        return matches

    # Word similarity rather than plain similarity: the customer types one word and the
    # name is four, so comparing the query against the whole string dilutes the score
    # below any usable threshold. Written as the %> operator and not as a comparison on
    # word_similarity(), because only the operator reads the trigram index.
    name_field = f"name_{language}"
    return (
        products.filter(**{f"{name_field}__trigram_word_similar": term})
        .annotate(similarity=TrigramWordSimilarity(term, name_field))
        .order_by("-similarity", "id")
    )


def count_active_products() -> int:
    """How many products the catalogue holds, for the storefront to state."""
    active_products: int = Product.objects.active().count()
    return active_products


def list_storefront_categories() -> QuerySet[Category]:
    """The top level of the tree, in tree order, for the site navigation."""
    return Category.objects.active().filter(depth=1)


def list_newest_products(limit: int) -> QuerySet[Product]:
    """The most recently added active products, with everything a card shows.

    Price and availability are annotated rather than walked through the relations: a
    grid of cards reading `product.variants` and then `variant.stock` is the N+1 this
    page would be judged by, and both answers are one aggregate over the variants.
    """
    # Asked through the variant rather than through inventory.StockItem so that the
    # catalogue keeps reading its own models; the join is the same either way.
    sellable = ProductVariant.objects.filter(
        product=OuterRef("pk"),
        is_active=True,
        stock__quantity_on_hand__gt=F("stock__quantity_reserved"),
    )
    active_variant = Q(variants__is_active=True)
    products: QuerySet[Product] = (
        Product.objects.active()
        # The search vectors are an index payload; a card renders none of them and three
        # tsvectors per row would be the largest thing on the wire.
        .defer("search_vector_uk", "search_vector_ru", "search_vector_en")
        .select_related("brand", "category")
        .prefetch_related("images")
        .annotate(
            min_price=Min("variants__price", filter=active_variant),
            max_price=Max("variants__price", filter=active_variant),
            has_stock=Exists(sellable),
        )
        .order_by("-created_at", "-id")
    )
    return products[:limit]
