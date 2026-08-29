"""The catalogue. A product is the card a customer reads, a variant is what they buy."""

from typing import Any, ClassVar, Self, TypeVar

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector, SearchVectorField
from django.db import models
from django.db.models import Func, Transform
from django.db.models.expressions import CombinedExpression
from treebeard.mp_tree import MP_Node, MP_NodeManager, MP_NodeQuerySet

from core.models import TimestampedModel
from core.money import Money

_ActiveModelT = TypeVar("_ActiveModelT", bound=models.Model)

# The text search configuration each language is indexed and queried with (ADR 0005).
# PostgreSQL ships none for Ukrainian, so Ukrainian is indexed word by word and leans on
# unaccent and the trigram fallback instead of a stemmer.
SEARCH_CONFIGS = {"uk": "simple", "ru": "russian", "en": "english"}


class ImmutableUnaccent(Func):
    """unaccent() pinned to a named dictionary so PostgreSQL accepts it as immutable.

    The one-argument unaccent() is only STABLE, because the dictionary behind it can be
    replaced, and PostgreSQL refuses a stable function in a generated column or an index
    expression. The wrapper created in migration 0003 names the dictionary explicitly,
    which makes the result depend on nothing but the argument.
    """

    function = "immutable_unaccent"
    output_field = models.TextField()


def _search_vector(language: str) -> CombinedExpression:
    """The stored search document for one language: name weighted above description."""
    config = SEARCH_CONFIGS[language]
    return SearchVector(
        ImmutableUnaccent(f"name_{language}"), weight="A", config=config
    ) + SearchVector(ImmutableUnaccent(f"description_{language}"), weight="B", config=config)


class ActiveQuerySet(models.QuerySet[_ActiveModelT]):
    """Everything the storefront shows is filtered through active() first."""

    def active(self) -> Self:
        return self.filter(is_active=True)


class ActiveManager(models.Manager[_ActiveModelT]):
    """The manager half of ActiveQuerySet, written out rather than built by as_manager().

    modeltranslation replaces the manager class of a registered model with one it builds
    at import time, and django-stubs cannot map a class with no importable name back to
    a type. A named class and a declared attribute give it one; Category already carries
    a written-out manager, for a different reason.
    """

    def get_queryset(self) -> ActiveQuerySet[_ActiveModelT]:
        return ActiveQuerySet(self.model, using=self._db)

    def active(self) -> ActiveQuerySet[_ActiveModelT]:
        return self.get_queryset().active()


# Category cannot reuse ActiveQuerySet: it has to descend from treebeard's queryset,
# which brings the cascading delete that keeps the tree free of orphans.
class CategoryQuerySet(MP_NodeQuerySet):
    def active(self) -> Self:
        return self.filter(is_active=True)

    def _rewrite_f(self, expression: Any) -> Any:
        """Stop modeltranslation from walking into an expression it cannot rewrite.

        modeltranslation looks for F() inside a filter or update value by descending
        through lhs and rhs and assigning to them. treebeard writes depth as
        Length("path") / steplen when it moves or repairs a branch, and Transform.lhs is
        a read-only property, so the descent raises AttributeError and the move fails.
        Nothing in a tree maintenance expression names a translated column.
        """
        if isinstance(expression, Transform):
            return expression
        # The method arrives with the multilingual queryset class modeltranslation
        # builds around this one at registration time.
        return super()._rewrite_f(expression)  # type: ignore[misc]


class CategoryManager(MP_NodeManager):
    # The tree API lives on the manager, so active() is added to it rather than put in
    # its place: a plain manager would take get_root_nodes, add_child and move with it.
    def get_queryset(self) -> CategoryQuerySet:
        return CategoryQuerySet(self.model, using=self._db).order_by("path")

    def active(self) -> CategoryQuerySet:
        return self.get_queryset().active()


# MP_Node comes first so that treebeard's manager, Meta and tree methods win the MRO;
# TimestampedModel only contributes two fields.
class Category(MP_Node, TimestampedModel):
    """A node of the catalogue tree, stored as a materialized path (django-treebeard)."""

    name = models.CharField(max_length=150)
    # The slug is unique across the whole tree, not within a parent: a category URL is
    # /category/<slug>/ and carries no ancestors, so two branches cannot share one.
    slug = models.SlugField(max_length=150, unique=True)
    is_active = models.BooleanField(default=True)

    objects: ClassVar[CategoryManager] = CategoryManager()

    class Meta:
        verbose_name_plural = "categories"

    def __str__(self) -> str:
        return self.name


class Brand(models.Model):
    """A manufacturer. Customers filter by it and it gets a page of its own."""

    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=100, unique=True)
    is_active = models.BooleanField(default=True)

    objects = ActiveManager["Brand"]()

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Product(TimestampedModel):
    """The catalogue entry. It carries no price; its variants do (ADR 0009)."""

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    description = models.TextField(blank=True)
    # PROTECT on both: a category or a brand that still has products is a mistake to
    # refuse, not a cascade to run.
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    brand = models.ForeignKey(
        Brand, on_delete=models.PROTECT, related_name="products", null=True, blank=True
    )
    is_active = models.BooleanField(default=True)

    # One document per language, because each language stems differently. Generated
    # rather than filled by a signal or a service: a column the database computes cannot
    # drift away from the row, while a column written by code drifts the first time a
    # write path forgets it -- an import, a data migration, a bulk_update in the admin.
    search_vector_uk = models.GeneratedField(
        expression=_search_vector("uk"), output_field=SearchVectorField(), db_persist=True
    )
    search_vector_ru = models.GeneratedField(
        expression=_search_vector("ru"), output_field=SearchVectorField(), db_persist=True
    )
    search_vector_en = models.GeneratedField(
        expression=_search_vector("en"), output_field=SearchVectorField(), db_persist=True
    )

    objects = ActiveManager["Product"]()

    class Meta:
        indexes = [
            # Two indexes per language, for the two halves of catalog.selectors.
            # search_products: the ranked full-text query, and the trigram fallback that
            # catches a misspelled name when the full-text query returns nothing.
            GinIndex(fields=["search_vector_uk"], name="product_fts_uk"),
            GinIndex(fields=["search_vector_ru"], name="product_fts_ru"),
            GinIndex(fields=["search_vector_en"], name="product_fts_en"),
            GinIndex(fields=["name_uk"], opclasses=["gin_trgm_ops"], name="product_name_trgm_uk"),
            GinIndex(fields=["name_ru"], opclasses=["gin_trgm_ops"], name="product_name_trgm_ru"),
            GinIndex(fields=["name_en"], opclasses=["gin_trgm_ops"], name="product_name_trgm_en"),
            # The catalogue listing, catalog.selectors.list_catalog_products. Both are
            # partial on is_active because the storefront never asks for anything else,
            # and both carry the primary key because every ordering the listing offers
            # ends in it -- an index that stops at created_at leaves the tie-break to a
            # sort node and the LIMIT cannot come off the index alone.
            models.Index(
                fields=["-created_at", "-id"],
                condition=models.Q(is_active=True),
                name="product_active_recent",
            ),
            # The same listing narrowed to one branch of the tree, which is what
            # /category/<slug>/ asks for and what the paginator counts there.
            models.Index(
                fields=["category", "-created_at", "-id"],
                condition=models.Q(is_active=True),
                name="product_active_category_recent",
            ),
        ]

    def __str__(self) -> str:
        return self.name


# Timestamped for the sitemap, not for an audit trail: a price lives on the variant
# (ADR 0009) and a photograph on the image, so a product whose last-modified date came
# from its own row alone would tell a search engine nothing had changed when a price
# had. The rich result then keeps quoting a price the shop no longer charges.
class ProductVariant(TimestampedModel):
    """The sellable unit. The cart, the order and the stock ledger all point here."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="variants")
    sku = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=100)
    price = models.DecimalField(max_digits=12, decimal_places=2)
    # Spool size, line diameter, hook number. Unvalidated by design (ADR 0009); the
    # controlled vocabulary arrives with the faceted filtering that would need it.
    attributes = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    # Display order, set by whoever enters the product. Neither name nor price is the
    # right sort key: a name that is a number ("110") sorts as text, alongside "50" in
    # the wrong place, and price only correlates with size -- it is not obliged to
    # track it, so a discount or a premium finish would silently reshuffle the shelf.
    # A rod's lengths or a line's diameters have one order a customer expects,
    # ascending, and nothing about a variant's other fields is guaranteed to reproduce it.
    position = models.PositiveSmallIntegerField(default=0)

    objects = ActiveManager["ProductVariant"]()

    class Meta:
        # A total order, for the same reason ProductImage has one: the card, the admin
        # inline and the serializer all read product.variants and a customer who
        # reloads must not be shown the line diameters in a new sequence. name and id
        # stay as the tie-break after position: two variants sharing a position must
        # still come back in the same sequence on every request.
        ordering = ["position", "name", "id"]
        indexes = [
            # The lowest and highest price of a product, which the listing annotates
            # with a subquery per row and then filters and sorts on. Covering, so that
            # the aggregate is answered from the index without touching the table, and
            # partial for the same reason as the two on Product.
            models.Index(
                fields=["product", "price"],
                condition=models.Q(is_active=True),
                name="variant_active_price",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(price__gte=0), name="variant_price_not_negative"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.sku} {self.name}"

    @property
    def price_money(self) -> Money:
        return Money(self.price, settings.SHOP_CURRENCY)


# Timestamped for the same reason as ProductVariant above.
class ProductImage(TimestampedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    # 100 characters is the Django default and a long original file name overruns it
    # under the products/ prefix, which fails on write rather than on upload.
    image = models.ImageField(upload_to="products/", max_length=255)
    # Required: the text is read out to a customer using a screen reader and indexed by
    # search engines, and an image nobody described is an image nobody can find.
    alt_text = models.CharField(max_length=200)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        # The first image is the main one, so the order has to be total: two images
        # sharing a sort_order would otherwise trade places between requests.
        ordering = ["sort_order", "id"]

    def __str__(self) -> str:
        return self.alt_text
