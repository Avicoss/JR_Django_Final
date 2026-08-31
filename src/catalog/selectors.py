"""Read queries over the catalogue."""

from collections import defaultdict
from dataclasses import dataclass, field
from typing import NamedTuple

from django.conf import settings
from django.contrib.postgres.search import SearchQuery, SearchRank, TrigramWordSimilarity
from django.db.models import (
    Avg,
    Count,
    Exists,
    F,
    FloatField,
    Max,
    Min,
    OrderBy,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce
from django.utils.translation import get_language

from catalog.models import (
    SEARCH_CONFIGS,
    Brand,
    Category,
    ImmutableUnaccent,
    Product,
    ProductVariant,
)

DEFAULT_SORT = "newest"

# reviews.models.ReviewStatus.PUBLISHED's value, repeated rather than imported: reviews
# depends on the catalogue (a review names a product) and importing it back here would
# close that into a cycle, the same reason ordered_quantity below reads order_items
# through a string relation instead of importing orders. Pinned against a rename by
# test_catalog_rating_status_matches_reviews_model in reviews/tests/test_catalog_rating.py.
_PUBLISHED_REVIEW_STATUS = "published"

# Every ordering ends in the primary key, and that is not decoration. Pagination cuts
# one ordering into pages with LIMIT and OFFSET, and rows the ordering leaves tied may
# come back in a different sequence for every page: a product then appears on two pages
# and another appears on none, silently.
CATALOG_SORTS: dict[str, tuple[OrderBy, ...]] = {
    DEFAULT_SORT: (F("created_at").desc(), F("id").desc()),
    "price_asc": (F("min_price").asc(nulls_last=True), F("id").desc()),
    "price_desc": (F("min_price").desc(nulls_last=True), F("id").desc()),
    "popular": (F("ordered_quantity").desc(), F("id").desc()),
}


class SearchResult(NamedTuple):
    """What search_products found, and which of its two passes found it.

    A view has to tell a customer apart from a typo: the full-text pass answers a real
    match and the trigram pass answers "nothing matched, but this looks close." Folding
    that distinction into a boolean on the return value is the smallest change that lets
    a caller make the two look different, without asking search_products to render
    anything itself.
    """

    products: QuerySet[Product]
    is_fallback: bool


def search_products(term: str) -> SearchResult:
    """Active products matching `term` in the active language, best match first.

    Two passes, never mixed. The full-text pass ranks name above description and is the
    only one that runs when it finds anything; trigram matching on the name is the
    fallback for a misspelling, and folding it into the first pass would push rows that
    merely look like the term in among rows that actually contain it.
    """
    term = term.strip()
    if not term:
        # Carries a `rank` annotation for the same reason the full-text branch below
        # does: callers -- catalog.filters.SearchProductFilter's relevance sort in
        # particular -- read is_fallback to decide which annotation to order by, and an
        # empty queryset that skipped it would fail to build its ORDER BY clause despite
        # never returning a row to sort.
        empty: QuerySet[Product] = Product.objects.none().annotate(
            rank=Value(0.0, output_field=FloatField())
        )
        return SearchResult(empty, is_fallback=False)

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
        return SearchResult(matches, is_fallback=False)

    # Word similarity rather than plain similarity: the customer types one word and the
    # name is four, so comparing the query against the whole string dilutes the score
    # below any usable threshold. Written as the %> operator and not as a comparison on
    # word_similarity(), because only the operator reads the trigram index.
    name_field = f"name_{language}"
    fallback = (
        products.filter(**{f"{name_field}__trigram_word_similar": term})
        .annotate(similarity=TrigramWordSimilarity(term, name_field))
        .order_by("-similarity", "id")
    )
    return SearchResult(fallback, is_fallback=True)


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

    `active_variant_count` and `single_variant_sku` carry the same meaning they do in
    `_with_catalog_annotations`, computed here through the join this function already
    pays for rather than a second subquery: with `variants__price` already joined for
    `min_price`, an extra aggregate over the same alias adds a column, not a query.
    `single_variant_sku` reads as Min rather than a plain lookup because an aggregate is
    what a GROUP BY query can return per product; it is only ever one row wide when
    active_variant_count is 1, which is the only time a template reads it.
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
            active_variant_count=Count("variants", filter=active_variant, distinct=True),
            single_variant_sku=Min("variants__sku", filter=active_variant),
        )
        .order_by("-created_at", "-id")
    )
    return products[:limit]


def filter_by_category_subtree(
    products: QuerySet[Product], category: Category
) -> QuerySet[Product]:
    """Products of a category and of everything below it in the tree.

    A customer who opens "Reels" expects spinning reels and baitcasters alike, so the
    branch is what a category page shows. The tree is a materialized path, which turns
    the whole subtree into a prefix match on one column; the index Django creates for
    the unique path serves it, and no recursion or second query is involved.
    """
    return products.filter(category__path__startswith=category.path)


def _with_catalog_annotations(products: QuerySet[Product]) -> QuerySet[Product]:
    """Price range, availability and variant count, as correlated subqueries.

    Shared between the catalogue listing and search results, so that the filters, the
    sort keys and the paginator behave identically over either: both need `min_price`
    to filter and sort on and `has_stock` to filter on. Demand (`ordered_quantity`) is
    deliberately not here -- see _with_popularity below.

    `active_variant_count` and `single_variant_sku` exist for the card's add-to-cart
    control (ADR 0009: the variant, not the product, is what a customer adds), so a
    template can tell a one-variant product from one that needs the product page to
    choose on without ever touching `product.variants` -- which is the query per card
    this function's docstring already warns a join would cost.

    Every derived value is a correlated subquery and not a join with GROUP BY. A join
    over the variants multiplies the product row, which the paginator would then count
    twice and the grid would show twice; the grouping it forces also has to consume the
    whole catalogue before the first page can be taken off it, while a subquery leaves
    the ordering free to walk an index and stop after one page.
    """
    active_variants = ProductVariant.objects.filter(product=OuterRef("pk"), is_active=True)

    def over_active_variants(aggregate: Count | Min | Max) -> Subquery:
        return Subquery(
            active_variants.order_by().values("product").annotate(value=aggregate).values("value")
        )

    sellable = active_variants.filter(stock__quantity_on_hand__gt=F("stock__quantity_reserved"))

    return (
        products.select_related("brand", "category")
        .prefetch_related("images")
        .annotate(
            min_price=over_active_variants(Min("price")),
            max_price=over_active_variants(Max("price")),
            has_stock=Exists(sellable),
            active_variant_count=over_active_variants(Count("id")),
            # Sliced to one row so a product with several variants cannot make the
            # subquery return more than one -- Postgres would refuse the whole query,
            # not just this column. The row it picks is only ever read by the template
            # when active_variant_count says there is exactly one to pick from.
            single_variant_sku=Subquery(active_variants.order_by("sku").values("sku")[:1]),
        )
    )


def _with_popularity(products: QuerySet[Product]) -> QuerySet[Product]:
    """How many units of a product have ever been ordered, as a correlated subquery.

    Split out of _with_catalog_annotations on purpose (task 7.2): CATALOG_SORTS is the
    only reader ordered_quantity has anywhere in this codebase -- no template renders
    it, no filter narrows on it -- so sort_catalog_products is the only caller of this
    function, and only when a customer actually asked for "most popular". Every other
    sort, four of the five, used to pay for this correlated aggregate over every order
    line ever placed against a product's variants and never look at the answer; at
    20 000 products and 200 000 orders that was the largest single cost on a deep page
    of the plain listing and on the popular listing's own first page (see the numbers
    below and in the pull request).

    Demand is read back through the reverse accessor of orders.OrderItem. The catalogue
    does not import the orders module: orders already depends on the catalogue, and
    importing it back would close the cycle between the two.
    """
    ordered_quantity = Subquery(
        ProductVariant.objects.filter(product=OuterRef("pk"))
        .order_by()
        .values("product")
        .annotate(ordered=Sum("order_items__quantity"))
        .values("ordered")
    )
    # Coalesce, so that a product nobody has ordered sorts as zero rather than as NULL
    # and the popularity ordering stays total.
    return products.annotate(ordered_quantity=Coalesce(ordered_quantity, 0))


def list_catalog_products(category: Category | None = None) -> QuerySet[Product]:
    """Active products with the price and availability the listing works from."""
    products: QuerySet[Product] = _with_catalog_annotations(
        # The search vectors are an index payload; the listing renders none of them and
        # three tsvectors of a full description per row would dominate the result set.
        Product.objects.active().defer("search_vector_uk", "search_vector_ru", "search_vector_en")
    ).order_by(*CATALOG_SORTS[DEFAULT_SORT])
    if category is not None:
        products = filter_by_category_subtree(products, category)
    return products


def list_search_results(term: str) -> SearchResult:
    """Search results carrying the same annotations as the catalogue listing.

    search_products alone has none of them: price and availability are what the shared
    filters and the non-relevance sort keys act on, and without them a search page
    reusing catalog.filters.ProductFilter would fail the moment a customer touched the
    price range or the "in stock" tick.
    """
    matches, is_fallback = search_products(term)
    return SearchResult(_with_catalog_annotations(matches), is_fallback)


def sort_catalog_products(products: QuerySet[Product], sort: str) -> QuerySet[Product]:
    """Order the listing by one of the keys in CATALOG_SORTS, unknown keys falling back.

    The one place that decides whether a customer asked for "most popular": adding
    _with_popularity here, rather than in every caller regardless of the sort in force,
    means the same `sort` value that picks the ordering is the value that decides
    whether ordered_quantity is computed at all -- catalog.filters.ProductFilter.
    apply_sort calls this with the sort field's own cleaned value, already resolved
    against SORT_CHOICES and already defaulted when the query string carried none
    (ProductFilter.__init__), so there is no second, independent reading of the
    request that could disagree with it.
    """
    resolved_sort = sort if sort in CATALOG_SORTS else DEFAULT_SORT
    if resolved_sort == "popular":
        products = _with_popularity(products)
    return products.order_by(*CATALOG_SORTS[resolved_sort])


def list_filter_brands() -> QuerySet[Brand]:
    """Brands offered as filter options, in the name order Brand.Meta already sets."""
    return Brand.objects.active()


@dataclass
class CategoryNode:
    """A tree row as the sidebar renders it: the category plus the two flags a
    <details> section needs, computed once here instead of re-derived in the template.
    """

    category: Category
    is_current: bool
    children: list["CategoryNode"] = field(default_factory=list)
    is_open: bool = False


def list_catalog_category_tree(current: Category | None) -> list[CategoryNode]:
    """The two-level tree the catalogue sidebar browses: five root branches, each
    carrying its own children.

    One query for the whole tree, not the five a template calling get_children() on
    every root would spend: a child's path is its parent's path with one more
    steplen-wide segment appended, so grouping by that prefix in Python is the same
    grouping get_children() would have asked the database for, one root at a time.
    Nothing beyond depth 2 is read -- the catalogue this selector serves is two levels
    deep, and a third level would need its own pass, not a deeper filter here.

    `current` is the category the page is already showing -- the view resolved it from
    the URL slug before this selector ever runs, so marking a node against it costs
    nothing further. Every node gets `is_current`; every root also gets `is_open`, true
    for the branch holding `current` so the template only ever reads a flag instead of
    repeating the path arithmetic that produced it.
    """
    categories = list(Category.objects.active().filter(depth__lte=2))
    children_by_parent_path: dict[str, list[CategoryNode]] = defaultdict(list)
    roots: list[CategoryNode] = []
    for category in categories:
        is_current = current is not None and category.pk == current.pk
        node = CategoryNode(category=category, is_current=is_current)
        if category.depth == 1:
            roots.append(node)
        else:
            children_by_parent_path[category.path[: -Category.steplen]].append(node)
    for root in roots:
        children = children_by_parent_path[root.category.path]
        root.children = children
        root.is_open = root.is_current or any(child.is_current for child in children)
    return roots


def list_child_categories(category: Category) -> QuerySet[Category]:
    """The immediate children of a category, so a customer can walk down the branch.

    Written as a prefix match plus a depth rather than through treebeard's get_children,
    because active() has to be part of the same query and the prefix reads the same
    index either way.
    """
    return Category.objects.active().filter(
        depth=category.depth + 1, path__startswith=category.path
    )


def get_storefront_products() -> QuerySet[Product]:
    """Active products with the relations the product page reads, unfiltered by slug.

    Left for the view to narrow with .get(slug=...), so a lookup that misses raises the
    same Http404 the generic DetailView already knows how to turn a slug into.

    avg_rating and review_count are read through the reverse relation rather than
    through reviews.models, the same technique list_variants_with_stock uses for stock
    and _with_catalog_annotations uses for ordered_quantity: the catalogue keeps reading
    only its own models, and a JOIN answers the aggregate over one row (this method is
    always narrowed to a single product by the caller) at no extra query.
    """
    products: QuerySet[Product] = (
        Product.objects.active()
        # An index payload, not content: the page renders none of the three vectors.
        .defer("search_vector_uk", "search_vector_ru", "search_vector_en")
        .select_related("brand", "category")
        .prefetch_related("images")
        .annotate(
            avg_rating=Avg("reviews__rating", filter=Q(reviews__status=_PUBLISHED_REVIEW_STATUS)),
            review_count=Count("reviews", filter=Q(reviews__status=_PUBLISHED_REVIEW_STATUS)),
        )
    )
    return products


def list_variants_with_stock(product: Product) -> QuerySet[ProductVariant]:
    """A product's active variants, each carrying what the ledger currently allows.

    Read through the reverse relation rather than through inventory.models, so the
    catalogue keeps reading its own models; the join is the same either way. A variant
    the ledger has never touched has no StockItem row, and Coalesce is what keeps that
    variant rendering as unavailable instead of the join raising on a missing one.
    """
    variants: QuerySet[ProductVariant] = (
        ProductVariant.objects.active()
        .filter(product=product)
        .annotate(
            quantity_available=Coalesce(F("stock__quantity_on_hand"), Value(0))
            - Coalesce(F("stock__quantity_reserved"), Value(0))
        )
    )
    return variants
