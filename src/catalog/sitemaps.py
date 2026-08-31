"""The XML sitemap: which addresses a crawler is invited to walk, and when each changed."""

from datetime import datetime
from typing import TYPE_CHECKING

from django.contrib.sitemaps import Sitemap
from django.db.models import Max, OuterRef, QuerySet, Subquery
from django.db.models.functions import Greatest
from django.urls import reverse

from catalog.models import Category, Product, ProductImage, ProductVariant

# django-stubs types Sitemap over the item it lists, but Django implements no
# __class_getitem__ on it, so the parameter can only be written down where the type
# checker is the only reader. catalog.views does the same for the generic views.
if TYPE_CHECKING:
    _ProductSitemap = Sitemap[Product]
    _CategorySitemap = Sitemap[Category]
    _RouteSitemap = Sitemap[str]
else:
    _ProductSitemap = _CategorySitemap = _RouteSitemap = Sitemap


class StorefrontPagesSitemap(_RouteSitemap):
    """The fixed storefront addresses: the home page and the catalogue entry point.

    Neither carries a last-modified date. Nothing in the database records when either
    of them last changed, and a date invented for the file is worse than no date.
    """

    # One <url> per language, the other two declared as alternates, plus x-default on
    # the prefixless address (ADR 0005). These are the same four links the page itself
    # carries in its head, so a crawler reading only one of the two sees the whole set.
    i18n = alternates = x_default = True

    def items(self) -> list[str]:
        return ["home", "catalog:product-list"]

    def location(self, item: str) -> str:
        return reverse(item)


class CategorySitemap(_CategorySitemap):
    """Every active category, at the address the site navigation points at."""

    i18n = alternates = x_default = True

    def items(self) -> QuerySet[Category]:
        # CategoryManager orders by path, which is a total order over the tree, so the
        # paginator below cuts this into sitemap pages the same way on every request.
        return Category.objects.active()

    def location(self, item: Category) -> str:
        return reverse("catalog:category", kwargs={"slug": item.slug})

    def lastmod(self, item: Category) -> datetime:
        return item.updated_at

    def get_latest_lastmod(self) -> datetime | None:
        # The one date the sitemap index prints for this section, as a single aggregate.
        # Left to Sitemap.get_latest_lastmod it would load every row and call lastmod()
        # on each to take the maximum.
        changed: dict[str, datetime | None] = Category.objects.active().aggregate(
            latest=Max("updated_at")
        )
        return changed["latest"]


class ProductSitemap(_ProductSitemap):
    """Every active product. One slug serves all three languages (ADR 0005)."""

    i18n = alternates = x_default = True

    # Sitemap.limit defaults to 50 000, which is also the protocol's own ceiling on a
    # single file, so 20 202 products was still one document -- exactly the case the
    # sitemap index exists to avoid, since django.contrib.sitemaps builds that document
    # by calling location() per item per language alternate, in Python, and none of it
    # is the database. limit counts <url> entries, not products -- i18n=True turns one
    # product into three -- so this cuts each file to about 333 products. Measured at
    # 20 202 products (task 7.2): one file cost 6.8 s to answer, cold. At limit 1 000 the
    # index lists 61 files at about 0.4 s each; 2 000 and 5 000 were also measured, at
    # about 0.5 s and 0.9 s a file. What this buys and what it costs, both measured:
    # the slowest single request falls from 6.8 s to 0.46 s, and a full cold crawl of
    # the section rises from 6.8 s to 25.2 s, because each file pays its own paginator
    # count and offset. That trade is deliberate and it is the one worth making here --
    # a single 6.8 s response holds a worker for 6.8 s and is what a timeout kills,
    # while 61 requests of under half a second each are paced by the crawler and are
    # cached separately for an hour afterwards (cache_page, config.urls). The cache
    # makes a cold render rare; this makes a cold render small.
    limit = 1000

    def items(self) -> QuerySet[Product]:
        # Ordered on purpose: the paginator cuts this queryset into sitemap pages with
        # LIMIT and OFFSET, and an unordered one may come back in a different sequence
        # per page -- a product would then be listed in two sitemaps and another in none.
        products: QuerySet[Product] = (
            Product.objects.active()
            .annotate(last_changed_at=_last_changed_at())
            .order_by("id")
            .only("slug", "updated_at")
        )
        return products

    def location(self, item: Product) -> str:
        return reverse("catalog:product-detail", kwargs={"slug": item.slug})

    def lastmod(self, item: Product) -> datetime:
        # last_changed_at is annotated onto the queryset by items() above, not a field
        # mypy can see on the model itself.
        changed: datetime = item.last_changed_at  # type: ignore[attr-defined]
        return changed

    def get_latest_lastmod(self) -> datetime | None:
        # The one date the sitemap index prints for this section, as a single aggregate
        # over the same annotation. Left to Sitemap.get_latest_lastmod it would load
        # every product and call lastmod() on each to take the maximum.
        changed: dict[str, datetime | None] = self.items().aggregate(latest=Max("last_changed_at"))
        return changed["latest"]


def _last_changed_at() -> Greatest:
    """When a product page last changed, its variants and images counted.

    What a crawler decides with: a price sits on the variant and a photograph on the
    image (ADR 0009), so a date taken from the product row alone would report nothing
    had changed when the price had, and the rich result would keep quoting the old one.

    Correlated subqueries rather than a join with GROUP BY, for the reason
    catalog.selectors._with_catalog_annotations gives: joining both relations at once
    multiplies the product row by variants times images. Max would survive that, the
    paginator that cuts this into sitemap files would not.

    A product with no images makes that subquery NULL, and PostgreSQL's GREATEST ignores
    NULL arguments rather than poisoning the result -- which is what makes the plain
    three-way call correct here and would not be on MySQL or Oracle.

    Inactive variants and images count too. Withdrawing one is a change to the page --
    the row disappears from it -- and that is the moment its updated_at moves. Editing a
    variant nobody can buy moves the date for nothing, which costs a crawl that finds
    the page unchanged; missing a withdrawal would leave a sold-out size advertised.
    """
    return Greatest(
        "updated_at",
        _latest_related(ProductVariant.objects.all()),
        _latest_related(ProductImage.objects.all()),
    )


def _latest_related(rows: QuerySet[ProductVariant] | QuerySet[ProductImage]) -> Subquery:
    return Subquery(
        rows.filter(product=OuterRef("pk"))
        .order_by()
        .values("product")
        .annotate(latest=Max("updated_at"))
        .values("latest")
    )


# The sections of /sitemap.xml. catalog:search is deliberately not one of them: a
# results page is a near-duplicate of the catalogue, is served with a noindex tag, and
# is closed in robots.txt as well.
STOREFRONT_SITEMAPS = {
    "pages": StorefrontPagesSitemap(),
    "categories": CategorySitemap(),
    "products": ProductSitemap(),
}
