"""What a page tells a search engine about itself: canonical address, language
alternates and the structured data describing what is on it."""

import json
from collections.abc import Iterable, Sequence
from typing import Any, NamedTuple

from django.conf import settings
from django.http import HttpRequest, QueryDict
from django.urls import ResolverMatch, reverse
from django.utils import translation
from django.utils.http import urlencode
from django.utils.safestring import SafeString, mark_safe

from catalog.models import Category, Product, ProductVariant

PAGE_PARAM = "page"

# The storefront addresses that declare a canonical URL at all, mapped to whether the
# page number is part of that address.
#
# Filters, the sort key and the selected variant appear in none of them. Each of those
# re-renders products the plain address already lists, so every combination of them
# would be one more near-duplicate of a page that is already indexed.
#
# Page numbers are the exception, and only on the two listings. Page two of the
# catalogue is not a duplicate of page one -- it holds different products, and a
# canonical pointing back at page one would ask a crawler to drop them.
#
# A route absent from this table gets no canonical tag and no hreflang. Search results
# are the case that matters: they are served noindex, and a canonical on a page that
# asks not to be indexed only sends a mixed signal.
CANONICAL_ROUTES = {
    "home": False,
    "catalog:product-list": True,
    "catalog:category": True,
    "catalog:product-detail": False,
}


class Crumb(NamedTuple):
    """One step of a breadcrumb trail, rendered and marked up from the same list."""

    name: str
    url: str


def page_seo(request: HttpRequest) -> dict[str, Any]:
    """The canonical address of the page being rendered and its language alternates.

    A context processor rather than something each view fills in, for the reason
    catalog.context_processors gives about the navigation: base.html renders these tags
    on every page, and a view that forgot to supply them would ship a page with no
    canonical and no hreflang without anything going wrong visibly.
    """
    match = request.resolver_match
    if match is None or match.view_name not in CANONICAL_ROUTES:
        return {}
    query = _canonical_query(request.GET, keeps_page=CANONICAL_ROUTES[match.view_name])
    canonical_path = f"{request.path}?{query}" if query else request.path
    return {
        "canonical_url": request.build_absolute_uri(canonical_path),
        "alternate_urls": _alternate_urls(request, match, query),
    }


def _canonical_query(params: QueryDict, *, keeps_page: bool) -> str:
    """The part of the query string that belongs in the canonical address."""
    page: str = params.get(PAGE_PARAM, "")
    narrowing = any(
        value for key, values in params.lists() for value in values if key != PAGE_PARAM
    )
    # A page narrowed by a filter, a sort key or a variant selection canonicalises to
    # the plain address, and the page number goes with them: page three of a filtered
    # listing holds different products from page three of the whole one, so keeping the
    # number would point at a page sharing nothing with this one. Page one is dropped
    # too, because it renders exactly what the address without it renders.
    if narrowing or not keeps_page or page in ("", "1"):
        return ""
    return urlencode({PAGE_PARAM: page})


def _alternate_urls(
    request: HttpRequest, match: ResolverMatch, query: str
) -> list[tuple[str, str]]:
    """The canonical address of this page in each language, and once more as x-default.

    Built by reversing the route that produced the page under each language rather than
    by rewriting the prefix of the current path: the route is what decides the address,
    and one slug serves all three languages (ADR 0005) only because the route says so.
    """
    paths = {code: _path_in(match, code, query) for code, _name in settings.LANGUAGES}
    alternates = [(code, request.build_absolute_uri(path)) for code, path in paths.items()]
    # The address with no language prefix, which LocaleMiddleware answers by sending a
    # visitor to whichever language their browser asks for. Reversing cannot produce it
    # -- every storefront route is inside i18n_patterns with prefix_default_language --
    # so the prefix is dropped from the default language's address, which is exactly
    # how django.contrib.sitemaps builds x-default. The two have to agree.
    default_path = paths[settings.LANGUAGE_CODE]
    prefixless = default_path.replace(f"/{settings.LANGUAGE_CODE}/", "/", 1)
    alternates.append(("x-default", request.build_absolute_uri(prefixless)))
    return alternates


def _path_in(match: ResolverMatch, language: str, query: str) -> str:
    with translation.override(language):
        path = reverse(match.view_name, args=match.args, kwargs=match.kwargs)
    return f"{path}?{query}" if query else path


def product_breadcrumbs(product: Product, ancestors: Iterable[Category]) -> list[Crumb]:
    """The trail from the home page down to a product, root category first."""
    branch = [*ancestors, product.category]
    return [
        Crumb(translation.gettext("Home"), reverse("home")),
        *(
            Crumb(step.name, reverse("catalog:category", kwargs={"slug": step.slug}))
            for step in branch
        ),
        Crumb(product.name, reverse("catalog:product-detail", kwargs={"slug": product.slug})),
    ]


def product_json_ld(
    request: HttpRequest, product: Product, variants: Sequence[ProductVariant]
) -> SafeString:
    """schema.org Product with one Offer per active variant.

    A variant is the sellable unit (ADR 0009), so the product has no single price to
    declare. Every active variant becomes an offer carrying its own SKU, price and
    availability; collapsing them into one figure would advertise a price for something
    that cannot be bought.

    Nothing this shop does not hold is stated. There is no delivery time and no seller
    organisation with an address, so neither field appears. aggregateRating is the one
    exception, and only when avg_rating and review_count -- annotated onto `product` by
    catalog.selectors.get_storefront_products, over published reviews only -- say there
    is one: a product nobody has reviewed yet gets no rating rather than a zero, which
    would be a rating nobody gave it.
    """
    product_url = request.build_absolute_uri(
        reverse("catalog:product-detail", kwargs={"slug": product.slug})
    )
    schema: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": product.name,
        "url": product_url,
        "offers": [_offer(product_url, variant) for variant in variants],
    }
    if product.description:
        schema["description"] = product.description
    if product.brand is not None:
        schema["brand"] = {"@type": "Brand", "name": product.brand.name}
    images = [request.build_absolute_uri(image.image.url) for image in product.images.all()]
    if images:
        schema["image"] = images
    # review_count is annotated by get_storefront_products, not a field mypy can see on
    # the model itself -- the same shape quantity_available takes on a variant.
    review_count: int = product.review_count  # type: ignore[attr-defined]
    if review_count:
        schema["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": f"{product.avg_rating:.1f}",  # type: ignore[attr-defined]
            "reviewCount": review_count,
            "bestRating": 5,
            "worstRating": 1,
        }
    return _json_ld(schema)


def _offer(product_url: str, variant: ProductVariant) -> dict[str, Any]:
    # quantity_available is annotated onto the queryset in
    # catalog.selectors.list_variants_with_stock, not a field mypy can see on the model.
    in_stock: bool = variant.quantity_available > 0  # type: ignore[attr-defined]
    return {
        "@type": "Offer",
        "name": variant.name,
        "sku": variant.sku,
        # The address that opens the page with this variant already selected, which is
        # what the offer is about; the page itself canonicalises back to product_url.
        "url": f"{product_url}?{urlencode({'variant': variant.sku})}",
        "price": f"{variant.price:.2f}",
        "priceCurrency": settings.SHOP_CURRENCY,
        "availability": (
            "https://schema.org/InStock" if in_stock else "https://schema.org/OutOfStock"
        ),
    }


def breadcrumb_json_ld(request: HttpRequest, crumbs: Sequence[Crumb]) -> SafeString:
    """schema.org BreadcrumbList over the same list the page renders as its trail."""
    return _json_ld(
        {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": position,
                    "name": crumb.name,
                    "item": request.build_absolute_uri(crumb.url),
                }
                for position, crumb in enumerate(crumbs, start=1)
            ],
        }
    )


# The three characters that could end the <script> element this JSON is embedded in,
# escaped the way django.utils.html.json_script escapes them. json_script itself cannot
# be used: it hardcodes type="application/json", and linked data has to announce
# application/ld+json.
_SCRIPT_ESCAPES = {ord("<"): "\\u003C", ord(">"): "\\u003E", ord("&"): "\\u0026"}


def _json_ld(schema: dict[str, Any]) -> SafeString:
    return mark_safe(json.dumps(schema, ensure_ascii=False).translate(_SCRIPT_ESCAPES))
