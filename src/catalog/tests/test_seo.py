"""What the storefront tells a crawler: the sitemap, robots.txt, canonical addresses,
language alternates and the structured data on a product page."""

import json
import re
import xml.etree.ElementTree as ElementTree
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from pytest_django.fixtures import DjangoAssertNumQueries

from catalog.models import Product, ProductImage, ProductVariant
from catalog.sitemaps import ProductSitemap
from catalog.tests.factories import (
    BrandFactory,
    CategoryFactory,
    ProductFactory,
    ProductImageFactory,
    ProductVariantFactory,
)
from inventory.models import MovementKind
from inventory.services import record_movement
from reviews.models import ReviewStatus
from reviews.tests.factories import ReviewFactory

pytestmark = pytest.mark.django_db

SITEMAP_NS = {
    "sitemap": "http://www.sitemaps.org/schemas/sitemap/0.9",
    "xhtml": "http://www.w3.org/1999/xhtml",
}

# Fields schema.org offers that this shop has no data behind. aggregateRating arrived
# with task 4.3 and is asserted separately below, present or absent depending on
# whether the product has a published review; individual `review` objects are not
# marked up, there is no delivery estimate, no return policy and no seller organisation
# with an address, so a page that declared any of the rest would be making it up.
UNSUPPORTED_SCHEMA_FIELDS = [
    "review",
    "priceValidUntil",
    "seller",
    "shippingDetails",
    "hasMerchantReturnPolicy",
    "itemCondition",
    "gtin",
    "mpn",
]


def _locations(client: Client, url: str) -> list[str]:
    response = client.get(url)
    assert response.status_code == 200
    root = ElementTree.fromstring(response.content)
    return [element.text or "" for element in root.findall("sitemap:url/sitemap:loc", SITEMAP_NS)]


def _index_entries(client: Client, section: str) -> list[str]:
    response = client.get("/sitemap.xml")
    assert response.status_code == 200
    root = ElementTree.fromstring(response.content)
    entries = [
        element.text or "" for element in root.findall("sitemap:sitemap/sitemap:loc", SITEMAP_NS)
    ]
    return [entry for entry in entries if f"sitemap-{section}.xml" in entry]


def _json_ld_blocks(body: str) -> list[dict[str, Any]]:
    found = re.findall(r'<script type="application/ld\+json">(.*?)</script>', body, re.DOTALL)
    return [json.loads(block) for block in found]


def _product_schema(body: str) -> dict[str, Any]:
    return next(block for block in _json_ld_blocks(body) if block["@type"] == "Product")


def _breadcrumb_schema(body: str) -> dict[str, Any]:
    return next(block for block in _json_ld_blocks(body) if block["@type"] == "BreadcrumbList")


def _alternates(body: str) -> dict[str, str]:
    found = re.findall(r'<link rel="alternate" hreflang="([^"]+)" href="([^"]+)">', body)
    return dict(found)


def _canonical(body: str) -> str | None:
    found = re.search(r'<link rel="canonical" href="([^"]+)">', body)
    return found.group(1) if found else None


def _lastmod_of(client: Client, slug: str) -> str:
    """The <lastmod> of the first sitemap entry for one product.

    Busts the page cache first: task 7.2 put /sitemap-products.xml behind
    cache_page, and every caller of this helper that asks twice in one test is
    standing in for a crawler visiting again after that cache has expired, not for
    the page somehow answering a write it has not been asked about again yet.
    """
    cache.clear()
    response = client.get("/sitemap-products.xml")
    root = ElementTree.fromstring(response.content)
    for entry in root.findall("sitemap:url", SITEMAP_NS):
        location = entry.find("sitemap:loc", SITEMAP_NS)
        lastmod = entry.find("sitemap:lastmod", SITEMAP_NS)
        if location is not None and slug in (location.text or ""):
            assert lastmod is not None and lastmod.text is not None
            return lastmod.text
    raise AssertionError(f"{slug} is not in the sitemap")


def _backdate(product: Product, days: int) -> str:
    """Age a product and everything under it, bypassing auto_now with an UPDATE."""
    moment = timezone.now() - timedelta(days=days)
    Product.objects.filter(pk=product.pk).update(updated_at=moment)
    ProductVariant.objects.filter(product=product).update(updated_at=moment)
    ProductImage.objects.filter(product=product).update(updated_at=moment)
    return timezone.localtime(moment).date().isoformat()


def _today() -> str:
    return timezone.localtime(timezone.now()).date().isoformat()


def _stocked_product(quantity: int = 5, **kwargs: Any) -> Product:
    product: Product = ProductFactory.create(**kwargs)
    variant = ProductVariantFactory.create(product=product)
    if quantity:
        record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=quantity)
    return product


def test_the_sitemap_index_names_every_section(client: Client) -> None:
    response = client.get("/sitemap.xml")

    assert response.status_code == 200
    assert response.headers["Content-Type"] == "application/xml"
    body = response.content.decode()
    for section in ("pages", "categories", "products"):
        assert f"http://testserver/sitemap-{section}.xml" in body


def test_the_sitemap_lists_active_products_in_every_language(client: Client) -> None:
    _stocked_product(slug="active-feeder-rod")

    locations = _locations(client, "/sitemap-products.xml")

    assert locations == [
        "http://testserver/uk/product/active-feeder-rod/",
        "http://testserver/ru/product/active-feeder-rod/",
        "http://testserver/en/product/active-feeder-rod/",
    ]


def test_the_sitemap_leaves_out_a_product_that_is_not_active(client: Client) -> None:
    _stocked_product(slug="on-the-shelf")
    ProductFactory.create(slug="withdrawn-from-sale", is_active=False)

    locations = _locations(client, "/sitemap-products.xml")

    assert any("on-the-shelf" in location for location in locations)
    assert not any("withdrawn-from-sale" in location for location in locations)


def test_the_sitemap_lists_active_categories_and_leaves_out_the_rest(client: Client) -> None:
    CategoryFactory.create(slug="spinning-reels")
    CategoryFactory.create(slug="discontinued-branch", is_active=False)

    locations = _locations(client, "/sitemap-categories.xml")

    assert any("spinning-reels" in location for location in locations)
    assert not any("discontinued-branch" in location for location in locations)


def test_a_sitemap_url_carries_its_three_language_alternates(client: Client) -> None:
    _stocked_product(slug="alternating-lure")

    response = client.get("/sitemap-products.xml")
    root = ElementTree.fromstring(response.content)
    first = root.findall("sitemap:url", SITEMAP_NS)[0]
    alternates = {
        link.attrib["hreflang"]: link.attrib["href"]
        for link in first.findall("xhtml:link", SITEMAP_NS)
    }

    assert set(alternates) == {"uk", "ru", "en", "x-default"}
    assert alternates["x-default"] == "http://testserver/product/alternating-lure/"


def test_a_products_last_modification_comes_from_the_row_itself(client: Client) -> None:
    product = _stocked_product(slug="dated-rod")

    # The sitemap format carries a date, not an instant, and the template renders it in
    # the shop's own time zone.
    assert _lastmod_of(client, "dated-rod") == (
        timezone.localtime(product.updated_at).date().isoformat()
    )


def test_a_change_of_price_moves_the_products_date_in_the_sitemap(client: Client) -> None:
    """The price is on the variant (ADR 0009), and it is the figure a rich result shows.

    A date that only tracked the product row would tell a crawler nothing had changed,
    and the search result would keep quoting a price the shop no longer charges.
    """
    product = ProductFactory.create(slug="repriced-rod")
    variant = ProductVariantFactory.create(product=product, price=Decimal("2000.00"))
    aged = _backdate(product, days=30)
    assert _lastmod_of(client, "repriced-rod") == aged

    variant.price = Decimal("2500.00")
    variant.save()

    assert _lastmod_of(client, "repriced-rod") == _today()


def test_a_replaced_photograph_moves_the_products_date_in_the_sitemap(client: Client) -> None:
    product = ProductFactory.create(slug="rephotographed-rod")
    ProductVariantFactory.create(product=product)
    image = ProductImageFactory.create(product=product, alt_text="Rod in the rain")
    aged = _backdate(product, days=30)
    assert _lastmod_of(client, "rephotographed-rod") == aged

    image.image = "products/feeder-rod-replacement.jpg"
    image.save()

    assert _lastmod_of(client, "rephotographed-rod") == _today()


def test_a_withdrawn_variant_moves_the_products_date_in_the_sitemap(client: Client) -> None:
    """A size leaving the shelf changes the page as surely as a price does."""
    product = ProductFactory.create(slug="shortened-rod")
    ProductVariantFactory.create(product=product, sku="SHORTENED-330")
    retired = ProductVariantFactory.create(product=product, sku="SHORTENED-390")
    _backdate(product, days=30)

    retired.is_active = False
    retired.save()

    assert _lastmod_of(client, "shortened-rod") == _today()


def test_the_products_own_row_still_counts_when_nothing_below_it_moved(
    client: Client,
) -> None:
    product = ProductFactory.create(slug="renamed-rod")
    ProductVariantFactory.create(product=product)
    _backdate(product, days=30)

    product.name = "Renamed rod"
    product.save()

    assert _lastmod_of(client, "renamed-rod") == _today()


def test_the_sitemap_costs_the_same_number_of_queries_whatever_the_catalogue_holds(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    """The date now spans three tables, which is the shape that turns into an N+1."""
    for number in range(2):
        product = ProductFactory.create(slug=f"counted-product-{number}")
        ProductVariantFactory.create(product=product, sku=f"COUNTED-{number}")
        ProductImageFactory.create(product=product)

    with django_assert_num_queries(1):
        client.get("/sitemap-products.xml")
    # The index asks two of the three sections for their latest date and for how many
    # files they need; the fixed pages have neither a date nor a query.
    with django_assert_num_queries(4):
        client.get("/sitemap.xml")

    for number in range(2, 12):
        product = ProductFactory.create(slug=f"counted-product-{number}")
        for suffix in ("a", "b", "c"):
            ProductVariantFactory.create(product=product, sku=f"COUNTED-{number}{suffix}")
            ProductImageFactory.create(product=product)

    # Both pages are cached (task 7.2), so the second round has to ask for the page
    # again rather than read back the smaller catalogue's answer.
    cache.clear()
    with django_assert_num_queries(1):
        client.get("/sitemap-products.xml")
    with django_assert_num_queries(4):
        client.get("/sitemap.xml")


def test_the_sitemap_stays_complete_once_a_section_needs_several_pages(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Twenty thousand products do not fit one sitemap file, and this is that shape.

    The limit is lowered rather than the catalogue grown: the behaviour under test is
    the index paginating a section and every page holding its own slice, which is the
    same whether the boundary falls at three URLs or at fifty thousand.
    """
    for number in range(4):
        _stocked_product(slug=f"paginated-product-{number}")
    monkeypatch.setattr(ProductSitemap, "limit", 3)

    entries = _index_entries(client, "products")
    listed = [location for entry in entries for location in _locations(client, entry)]

    # Four products in three languages, three URLs to a file.
    assert entries == [
        "http://testserver/sitemap-products.xml",
        "http://testserver/sitemap-products.xml?p=2",
        "http://testserver/sitemap-products.xml?p=3",
        "http://testserver/sitemap-products.xml?p=4",
    ]
    assert len(listed) == 12
    assert len(set(listed)) == 12


def test_the_sitemap_does_not_invite_a_crawler_into_the_search_results(
    client: Client,
) -> None:
    _stocked_product(slug="findable-rod")

    for section in ("pages", "categories", "products"):
        assert not any(
            "/search/" in location for location in _locations(client, f"/sitemap-{section}.xml")
        )


def test_robots_txt_is_served_as_plain_text_and_points_at_the_sitemap(client: Client) -> None:
    response = client.get("/robots.txt")

    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("text/plain")
    assert "Sitemap: http://testserver/sitemap.xml" in response.content.decode()


@pytest.mark.parametrize(
    "closed_path",
    ["/admin/", "/api/", "/i18n/", "/metrics", "/uk/search/", "/ru/search/", "/en/search/"],
)
def test_robots_txt_closes_what_should_not_be_crawled(client: Client, closed_path: str) -> None:
    body = client.get("/robots.txt").content.decode()

    assert f"Disallow: {closed_path}" in body


def test_robots_txt_leaves_the_catalogue_open(client: Client) -> None:
    """Filtered listings are resolved by the canonical tag, which needs the page fetched."""
    body = client.get("/robots.txt").content.decode()

    assert "Disallow: /uk/products/" not in body
    assert "Disallow: /uk/category/" not in body


@pytest.mark.parametrize(
    ("path", "expected_canonical"),
    [
        # A listing with filters or a sort key applied re-renders products the plain
        # address already lists.
        ("/en/products/?brand=shimano&sort=price_asc", "http://testserver/en/products/"),
        ("/en/products/?sort=price_desc", "http://testserver/en/products/"),
        # Page one is the address without the parameter.
        ("/en/products/?page=1", "http://testserver/en/products/"),
        # Page two is not a duplicate of page one: it holds different products.
        ("/en/products/?page=2", "http://testserver/en/products/?page=2"),
        # Filters win over the page number: page two of a narrowed listing has nothing
        # in common with page two of the whole one.
        ("/en/products/?page=2&in_stock=on", "http://testserver/en/products/"),
        # A category is a collection of its own, and its pages behave like the
        # catalogue's: the branch is canonical, and so is page two of the branch.
        ("/en/category/canonical-branch/", "http://testserver/en/category/canonical-branch/"),
        (
            "/en/category/canonical-branch/?page=2",
            "http://testserver/en/category/canonical-branch/?page=2",
        ),
        (
            "/en/category/canonical-branch/?brand=shimano",
            "http://testserver/en/category/canonical-branch/",
        ),
        # The variant picker selects between offers the page already carries in full.
        (
            "/en/product/canonical-rod/?variant=CANONICAL-SKU",
            "http://testserver/en/product/canonical-rod/",
        ),
        ("/en/product/canonical-rod/", "http://testserver/en/product/canonical-rod/"),
        ("/en/", "http://testserver/en/"),
    ],
)
def test_the_canonical_address_drops_everything_that_only_narrows_a_page(
    client: Client, path: str, expected_canonical: str
) -> None:
    category = CategoryFactory.create(slug="canonical-branch")
    for number in range(26):
        _stocked_product(slug=f"canonical-filler-{number}", category=category)
    product = ProductFactory.create(slug="canonical-rod", category=category)
    variant = ProductVariantFactory.create(product=product, sku="CANONICAL-SKU")
    record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=5)

    body = client.get(path).content.decode()

    assert _canonical(body) == expected_canonical


def test_a_search_results_page_declares_no_canonical_address(client: Client) -> None:
    """It asks not to be indexed at all; a canonical alongside that is a mixed signal."""
    body = client.get("/en/search/?q=rod").content.decode()

    assert _canonical(body) is None
    assert _alternates(body) == {}
    assert 'name="robots" content="noindex, nofollow"' in body


@pytest.mark.parametrize(
    "path",
    ["/en/", "/en/products/", "/en/category/hreflang-branch/", "/en/product/hreflang-rod/"],
)
def test_every_indexable_page_declares_three_languages_and_an_x_default(
    client: Client, path: str
) -> None:
    category = CategoryFactory.create(slug="hreflang-branch")
    _stocked_product(slug="hreflang-rod", category=category)

    alternates = _alternates(client.get(path).content.decode())

    assert set(alternates) == {"uk", "ru", "en", "x-default"}


def test_the_declared_language_versions_are_addresses_that_answer(client: Client) -> None:
    category = CategoryFactory.create(slug="reachable-branch")
    _stocked_product(slug="reachable-rod", category=category)

    alternates = _alternates(client.get("/uk/product/reachable-rod/").content.decode())

    for language in ("uk", "ru", "en"):
        assert client.get(alternates[language]).status_code == 200
    # The prefixless one is what LocaleMiddleware answers with the visitor's own
    # language, which is exactly what x-default means.
    x_default = client.get(alternates["x-default"])
    assert x_default.status_code == 302
    assert x_default.headers["Location"] == "/uk/product/reachable-rod/"


def test_the_canonical_and_the_alternates_agree_on_the_page_number(client: Client) -> None:
    """An alternate pointing at a page the canonical does not name is a contradiction."""
    for number in range(26):
        _stocked_product(slug=f"agreeing-product-{number}")

    body = client.get("/en/products/?page=2").content.decode()

    assert _canonical(body) == "http://testserver/en/products/?page=2"
    assert _alternates(body)["uk"] == "http://testserver/uk/products/?page=2"
    assert _alternates(body)["x-default"] == "http://testserver/products/?page=2"


def test_the_product_page_marks_up_one_offer_per_active_variant(client: Client) -> None:
    brand = BrandFactory.create(name="Shimano")
    product = ProductFactory.create(slug="three-variant-rod", brand=brand)
    stocked = ProductVariantFactory.create(product=product, sku="ROD-330", price=Decimal("2100.00"))
    sold_out = ProductVariantFactory.create(
        product=product, sku="ROD-360", price=Decimal("2450.00")
    )
    ProductVariantFactory.create(product=product, sku="ROD-390", is_active=False)
    record_movement(variant=stocked, kind=MovementKind.RECEIPT, quantity=4)

    schema = _product_schema(client.get("/en/product/three-variant-rod/").content.decode())

    assert [offer["sku"] for offer in schema["offers"]] == [stocked.sku, sold_out.sku]
    assert [offer["price"] for offer in schema["offers"]] == ["2100.00", "2450.00"]
    assert [offer["availability"] for offer in schema["offers"]] == [
        "https://schema.org/InStock",
        "https://schema.org/OutOfStock",
    ]
    assert {offer["priceCurrency"] for offer in schema["offers"]} == {"UAH"}
    assert schema["brand"] == {"@type": "Brand", "name": "Shimano"}


def test_the_marked_up_availability_follows_the_stock_ledger(client: Client) -> None:
    product = ProductFactory.create(slug="reserved-away-rod")
    variant = ProductVariantFactory.create(product=product, sku="RESERVED-ROD")
    record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=2)
    record_movement(variant=variant, kind=MovementKind.RESERVATION, quantity=2)

    schema = _product_schema(client.get("/en/product/reserved-away-rod/").content.decode())

    assert schema["offers"][0]["availability"] == "https://schema.org/OutOfStock"


def test_the_marked_up_product_states_nothing_the_shop_has_no_data_for(
    client: Client,
) -> None:
    product = ProductFactory.create(slug="honest-rod", description="")
    ProductVariantFactory.create(product=product, sku="HONEST-ROD")

    schema = _product_schema(client.get("/en/product/honest-rod/").content.decode())

    for field in UNSUPPORTED_SCHEMA_FIELDS:
        assert field not in schema
        assert all(field not in offer for offer in schema["offers"])
    # An empty description is left out rather than declared as an empty string.
    assert "description" not in schema
    assert "image" not in schema


def test_the_marked_up_product_is_valid_json_alongside_a_description_full_of_markup(
    client: Client,
) -> None:
    """A description is editor input, and </script> in it must not end the data block."""
    product = ProductFactory.create(
        slug="tricky-rod", description='A rod & a reel </script><script>alert("x")'
    )
    ProductVariantFactory.create(product=product, sku="TRICKY-ROD")

    body = client.get("/en/product/tricky-rod/").content.decode()
    schema = _product_schema(body)

    assert schema["description"] == 'A rod & a reel </script><script>alert("x")'
    assert "</script><script>alert" not in body


def test_the_marked_up_images_are_the_ones_the_page_shows(client: Client) -> None:
    product = ProductFactory.create(slug="photographed-rod")
    ProductVariantFactory.create(product=product, sku="PHOTO-ROD")
    image = ProductImageFactory.create(product=product, alt_text="Rod on the bank")

    schema = _product_schema(client.get("/en/product/photographed-rod/").content.decode())

    assert schema["image"] == [f"http://testserver{image.image.url}"]


def test_the_breadcrumb_markup_repeats_the_trail_the_page_renders(client: Client) -> None:
    root = CategoryFactory.create(name="Rods", slug="crumb-rods")
    branch = CategoryFactory.create(name="Feeder rods", slug="crumb-feeder", parent=root)
    product = ProductFactory.create(slug="crumbed-rod", name="Mistral 360", category=branch)
    ProductVariantFactory.create(product=product, sku="CRUMBED-ROD")

    body = client.get("/en/product/crumbed-rod/").content.decode()
    schema = _breadcrumb_schema(body)
    trail = re.search(r'<ol class="breadcrumbs__list">(.*?)</ol>', body, re.DOTALL)
    assert trail is not None
    visible = [
        re.sub(r"<[^>]+>", "", step).strip()
        for step in re.findall(r"<li.*?</li>", trail.group(1), re.DOTALL)
    ]

    assert [step["name"] for step in schema["itemListElement"]] == visible
    assert visible == ["Home", "Rods", "Feeder rods", "Mistral 360"]
    assert [step["position"] for step in schema["itemListElement"]] == [1, 2, 3, 4]
    assert schema["itemListElement"][-1]["item"] == "http://testserver/en/product/crumbed-rod/"


def test_a_product_with_no_reviews_is_marked_up_with_no_rating(client: Client) -> None:
    product = ProductFactory.create(slug="unrated-rod")
    ProductVariantFactory.create(product=product, sku="UNRATED-ROD")

    schema = _product_schema(client.get("/en/product/unrated-rod/").content.decode())

    assert "aggregateRating" not in schema


def test_a_product_with_published_reviews_is_marked_up_with_its_average(
    client: Client,
) -> None:
    product = ProductFactory.create(slug="rated-rod")
    ProductVariantFactory.create(product=product, sku="RATED-ROD")
    ReviewFactory.create(product=product, rating=5, status=ReviewStatus.PUBLISHED)
    ReviewFactory.create(product=product, rating=3, status=ReviewStatus.PUBLISHED)
    # Neither counts: one is not moderated yet, the other was moderated away.
    ReviewFactory.create(product=product, rating=1, status=ReviewStatus.PENDING)
    ReviewFactory.create(product=product, rating=1, status=ReviewStatus.REJECTED)

    schema = _product_schema(client.get("/en/product/rated-rod/").content.decode())

    assert schema["aggregateRating"] == {
        "@type": "AggregateRating",
        "ratingValue": "4.0",
        "reviewCount": 2,
        "bestRating": 5,
        "worstRating": 1,
    }


def test_a_listing_carries_no_structured_data_it_would_have_to_invent(
    client: Client,
) -> None:
    """There are breadcrumbs on the product page and nowhere else, so neither is a
    BreadcrumbList: markup that describes navigation a visitor cannot see is the kind
    that gets a site penalised."""
    _stocked_product(slug="listed-rod")

    assert _json_ld_blocks(client.get("/en/products/").content.decode()) == []
    assert _json_ld_blocks(client.get("/en/").content.decode()) == []
