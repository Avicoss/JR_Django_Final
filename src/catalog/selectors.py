"""Read queries over the catalogue."""

from django.conf import settings
from django.contrib.postgres.search import SearchQuery, SearchRank, TrigramWordSimilarity
from django.db.models import F, QuerySet, Value
from django.utils.translation import get_language

from catalog.models import SEARCH_CONFIGS, ImmutableUnaccent, Product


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
