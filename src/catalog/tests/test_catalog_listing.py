import re
from decimal import Decimal
from typing import Any

import pytest
from django.db.models import F
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import DjangoAssertNumQueries

from catalog.filters import SORT_CHOICES
from catalog.models import Product
from catalog.selectors import list_catalog_products, sort_catalog_products
from catalog.tests.factories import (
    BrandFactory,
    CategoryFactory,
    ProductFactory,
    ProductImageFactory,
    ProductVariantFactory,
)
from catalog.views import ProductListView
from inventory.models import MovementKind
from inventory.services import record_movement

pytestmark = pytest.mark.django_db

LISTING = "/en/products/"


def _stocked_product(price: str = "1000.00", quantity: int = 5, **kwargs: Any) -> Product:
    product: Product = ProductFactory.create(**kwargs)
    variant = ProductVariantFactory.create(product=product, price=Decimal(price))
    ProductImageFactory.create(product=product)
    if quantity:
        record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=quantity)
    return product


def _listed_ids(response: Any) -> list[int]:
    products: list[Product] = list(response.context["products"])
    return [product.pk for product in products]


def _filter_section_open(body: str, summary_text: str) -> bool:
    """Whether the <details> holding `summary_text` as its <summary> carries `open`.

    Matched on the summary's own text rather than on position, so the test does not
    care which section comes first in the markup -- only that the group named by this
    heading is the one being asked about.
    """
    match = re.search(
        rf'<details class="filter-group"([^>]*)>\s*<summary class="filter-label">'
        rf"{re.escape(summary_text)}</summary>",
        body,
    )
    assert match is not None, f"no <details> section found for {summary_text!r}"
    return "open" in match.group(1)


def _walk_every_page(client: Client, url: str, query: dict[str, str]) -> list[int]:
    """Collect the products of every page in turn, rewriting a row between requests.

    The rewrite is the point. An UPDATE moves the row to the end of the heap, so a
    listing whose ordering leaves rows tied gets a different sequence out of the
    database on the next page than it did on the first -- which is exactly how a
    customer ends up seeing one product twice and never seeing another.
    """
    collected: list[int] = []
    page = 1
    while True:
        response = client.get(url, {**query, "page": str(page)})
        assert response.status_code == 200
        collected += _listed_ids(response)
        Product.objects.filter(pk=collected[-1]).update(description="rewritten between pages")
        if not response.context["page_obj"].has_next():
            return collected
        page += 1


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_the_listing_answers_under_every_language_prefix(client: Client, language: str) -> None:
    _stocked_product()

    response = client.get(f"/{language}/products/")

    assert response.status_code == 200
    assert response.headers["Content-Language"] == language


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_a_category_page_answers_under_every_language_prefix(client: Client, language: str) -> None:
    category = CategoryFactory.create(name="Reels", slug="reels")
    _stocked_product(category=category)

    response = client.get(f"/{language}/category/reels/")

    assert response.status_code == 200
    assert response.headers["Content-Language"] == language


def test_an_unknown_category_is_not_an_empty_listing(client: Client) -> None:
    assert client.get("/en/category/no-such-branch/").status_code == 404


def test_an_inactive_category_has_no_page(client: Client) -> None:
    CategoryFactory.create(name="Retired", slug="retired", is_active=False)

    assert client.get("/en/category/retired/").status_code == 404


@pytest.mark.parametrize("sort", [key for key, _label in SORT_CHOICES])
def test_every_sort_paginates_completely(
    client: Client, monkeypatch: pytest.MonkeyPatch, sort: str
) -> None:
    """Walking the pages of any ordering yields the catalogue exactly once.

    Every product here shares one price and one creation moment and has been ordered
    zero times, so the sort key ties for all of them and only the tie-break in
    CATALOG_SORTS keeps the order total.
    """
    monkeypatch.setattr(ProductListView, "paginate_by", 4)
    for _ in range(11):
        _stocked_product(price="1000.00", quantity=0)
    Product.objects.update(created_at="2026-01-01T09:00:00+02:00")
    expected = set(Product.objects.values_list("pk", flat=True))

    collected = _walk_every_page(client, LISTING, {"sort": sort})

    assert len(collected) == len(expected)
    assert set(collected) == expected


@pytest.mark.parametrize("sort", [key for key, _label in SORT_CHOICES])
def test_every_ordering_ends_in_the_primary_key(sort: str) -> None:
    """The guarantee the walk above can only demonstrate for one of the four orderings.

    Whether a tie surfaces as a lost product depends on the plan the database happens to
    pick: an ordering fed by an index scan comes out stable by accident, and the same
    ordering fed by a sequential scan does not. The totality has to be in the ordering
    itself, so it is asserted there rather than left to a plan to reveal.
    """
    ordering = sort_catalog_products(list_catalog_products(), sort).query.order_by

    assert ordering[-1] == F("id").desc()


def test_the_default_ordering_is_newest_first(client: Client) -> None:
    older = _stocked_product(name="Older rod")
    newer = _stocked_product(name="Newer rod")
    Product.objects.filter(pk=older.pk).update(created_at="2026-01-01T09:00:00+02:00")
    Product.objects.filter(pk=newer.pk).update(created_at="2026-02-01T09:00:00+02:00")

    assert _listed_ids(client.get(LISTING))[0] == newer.pk


def test_sorting_by_price_reads_the_lowest_active_variant(client: Client) -> None:
    cheap = _stocked_product(price="100.00")
    dear = _stocked_product(price="900.00")
    # A second, dearer variant must not move the product: the card shows the lowest.
    ProductVariantFactory.create(product=cheap, price=Decimal("5000.00"))

    ascending = _listed_ids(client.get(LISTING, {"sort": "price_asc"}))
    descending = _listed_ids(client.get(LISTING, {"sort": "price_desc"}))

    assert ascending == [cheap.pk, dear.pk]
    assert descending == [dear.pk, cheap.pk]


def test_a_withdrawn_variant_does_not_set_the_price(client: Client) -> None:
    product = _stocked_product(price="900.00")
    ProductVariantFactory.create(product=product, price=Decimal("10.00"), is_active=False)

    listed = client.get(LISTING).context["products"][0]

    assert listed.min_price == Decimal("900.00")


def test_a_product_with_several_variants_is_listed_once_under_a_price_filter(
    client: Client,
) -> None:
    """The trap the annotations are subqueries for: a join would multiply the row."""
    product = _stocked_product(price="500.00")
    ProductVariantFactory.create(product=product, price=Decimal("600.00"))
    ProductVariantFactory.create(product=product, price=Decimal("700.00"))

    response = client.get(LISTING, {"price_min": "100", "price_max": "5000"})

    assert _listed_ids(response) == [product.pk]
    assert response.context["paginator"].count == 1


def test_a_single_variant_product_is_annotated_with_its_sku(client: Client) -> None:
    """The card's add-to-cart control reads this instead of walking product.variants."""
    product = _stocked_product()
    only_variant = product.variants.get()

    listed = client.get(LISTING).context["products"][0]

    assert listed.active_variant_count == 1
    assert listed.single_variant_sku == only_variant.sku


def test_a_multi_variant_product_is_annotated_with_its_variant_count(client: Client) -> None:
    product = _stocked_product()
    ProductVariantFactory.create(product=product, price=Decimal("1200.00"))
    ProductVariantFactory.create(product=product, price=Decimal("1500.00"))

    listed = client.get(LISTING).context["products"][0]

    assert listed.active_variant_count == 3


def test_a_withdrawn_variant_does_not_count_towards_active_variant_count(client: Client) -> None:
    product = _stocked_product()
    ProductVariantFactory.create(product=product, price=Decimal("1200.00"), is_active=False)

    listed = client.get(LISTING).context["products"][0]

    assert listed.active_variant_count == 1


def test_the_stated_count_is_the_number_of_products_the_catalogue_really_has(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ProductListView, "paginate_by", 3)
    for _ in range(7):
        _stocked_product()

    response = client.get(LISTING)

    assert response.context["paginator"].count == 7
    assert len(_listed_ids(response)) == 3
    assert "7 products" in response.content.decode()


def test_the_price_filter_narrows_the_listing(client: Client) -> None:
    cheap = _stocked_product(price="200.00")
    _stocked_product(price="9000.00")

    assert _listed_ids(client.get(LISTING, {"price_max": "1000"})) == [cheap.pk]


def test_the_brand_filter_narrows_the_listing(client: Client) -> None:
    shimano = BrandFactory.create(name="Shimano", slug="shimano")
    wanted = _stocked_product(brand=shimano)
    _stocked_product(brand=BrandFactory.create(name="Daiwa", slug="daiwa"))

    assert _listed_ids(client.get(LISTING, {"brand": "shimano"})) == [wanted.pk]


def test_the_availability_filter_narrows_the_listing(client: Client) -> None:
    on_the_shelf = _stocked_product(quantity=6)
    _stocked_product(quantity=0)

    assert _listed_ids(client.get(LISTING, {"in_stock": "on"})) == [on_the_shelf.pk]


def test_an_unticked_availability_box_does_not_ask_for_the_sold_out(client: Client) -> None:
    """An unchecked box cleans to False, which is a value django-filter would act on."""
    on_the_shelf = _stocked_product(quantity=6)
    sold_out = _stocked_product(quantity=0)

    listed = _listed_ids(client.get(LISTING, {"in_stock": ""}))

    assert set(listed) == {on_the_shelf.pk, sold_out.pk}


def test_the_category_page_narrows_the_listing(client: Client) -> None:
    reels = CategoryFactory.create(name="Reels", slug="reels")
    wanted = _stocked_product(category=reels)
    _stocked_product(category=CategoryFactory.create(name="Rods", slug="rods"))

    assert _listed_ids(client.get("/en/category/reels/")) == [wanted.pk]


def test_a_category_link_keeps_the_filters_already_in_force(client: Client) -> None:
    """Switching branch is a change of address, so the query string has to travel."""
    CategoryFactory.create(name="Reels", slug="reels")
    _stocked_product()

    body = client.get(LISTING, {"brand": "shimano", "sort": "price_asc"}).content.decode()

    assert "/en/category/reels/?brand=shimano&amp;sort=price_asc" in body


def test_filters_combine(client: Client) -> None:
    shimano = BrandFactory.create(name="Shimano", slug="shimano")
    daiwa = BrandFactory.create(name="Daiwa", slug="daiwa")
    reels = CategoryFactory.create(name="Reels", slug="reels")
    wanted = _stocked_product(category=reels, brand=shimano, price="800.00", quantity=4)
    _stocked_product(category=reels, brand=daiwa, price="800.00", quantity=4)
    _stocked_product(category=reels, brand=shimano, price="9000.00", quantity=4)
    _stocked_product(category=reels, brand=shimano, price="800.00", quantity=0)
    _stocked_product(brand=shimano, price="800.00", quantity=4)

    response = client.get(
        "/en/category/reels/",
        {"brand": "shimano", "price_max": "1000", "in_stock": "on"},
    )

    assert _listed_ids(response) == [wanted.pk]
    assert response.context["paginator"].count == 1


def test_a_category_page_shows_the_whole_branch_and_not_only_its_own_node(
    client: Client,
) -> None:
    """A customer who opens Reels expects the spinning reels filed under it."""
    reels = CategoryFactory.create(name="Reels", slug="reels")
    spinning = CategoryFactory.create(name="Spinning reels", slug="spinning-reels", parent=reels)
    baitcasting = CategoryFactory.create(name="Baitcasters", slug="baitcasters", parent=spinning)
    on_the_node = _stocked_product(category=reels)
    one_down = _stocked_product(category=spinning)
    two_down = _stocked_product(category=baitcasting)
    _stocked_product(category=CategoryFactory.create(name="Rods", slug="rods"))

    listed = _listed_ids(client.get("/en/category/reels/"))

    assert set(listed) == {on_the_node.pk, one_down.pk, two_down.pk}


def test_a_category_page_offers_its_children(client: Client) -> None:
    reels = CategoryFactory.create(name="Reels", slug="reels")
    CategoryFactory.create(name="Spinning reels", slug="spinning-reels", parent=reels)
    _stocked_product(category=reels)

    body = client.get("/en/category/reels/").content.decode()

    assert reverse("catalog:category", args=["spinning-reels"]) in body


def test_an_inactive_product_is_not_listed(client: Client) -> None:
    _stocked_product(name="Withdrawn rod", is_active=False)
    listed = _stocked_product(name="Sold rod")

    response = client.get(LISTING)

    assert _listed_ids(response) == [listed.pk]
    assert response.context["paginator"].count == 1


def test_the_listing_keeps_its_query_count_flat_as_the_catalogue_grows(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    for _ in range(3):
        _stocked_product()
    with django_assert_num_queries(6):
        client.get(LISTING)

    for _ in range(20):
        _stocked_product()
    with django_assert_num_queries(6):
        client.get(LISTING)


def test_a_category_page_keeps_its_query_count_flat_as_the_catalogue_grows(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    reels = CategoryFactory.create(name="Reels", slug="reels")
    for _ in range(3):
        _stocked_product(category=reels)
    with django_assert_num_queries(8):
        client.get("/en/category/reels/")

    for _ in range(20):
        _stocked_product(category=reels)
    with django_assert_num_queries(8):
        client.get("/en/category/reels/")


# Every key in CATALOG_SORTS: the annotations _with_catalog_annotations builds are the
# same queryset whichever key picks its ORDER BY, so a sort that grew the query count
# would be a sort reaching for something the others do not, not a coincidence of which
# one a test happened to cover.
@pytest.mark.parametrize("sort", [key for key in SORT_CHOICES if key[0] != "newest"])
def test_the_listing_keeps_its_query_count_flat_under_every_other_sort(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries, sort: tuple[str, str]
) -> None:
    sort_key = sort[0]
    for _ in range(3):
        _stocked_product()
    with django_assert_num_queries(6):
        client.get(LISTING, {"sort": sort_key})

    for _ in range(20):
        _stocked_product()
    with django_assert_num_queries(6):
        client.get(LISTING, {"sort": sort_key})


def test_the_listing_keeps_its_query_count_flat_as_variants_per_product_grow(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    """active_variant_count and single_variant_sku are correlated subqueries too.

    Unlike the tests above, which scale the number of products, this one holds the
    product count at one and grows the number of variants under it -- the shape of the
    N+1 a card reading product.variants in the template would have been judged by.
    """
    product = _stocked_product()
    with django_assert_num_queries(6):
        client.get(LISTING)

    for _ in range(10):
        ProductVariantFactory.create(product=product, price=Decimal("1200.00"))
    with django_assert_num_queries(6):
        client.get(LISTING)


def test_the_listing_keeps_its_query_count_flat_under_a_brand_filter(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    # One more than the plain listing's six: ModelMultipleChoiceFilter validates a
    # submitted slug against list_filter_brands()'s own queryset, which an unfiltered
    # request never has to ask.
    shimano = BrandFactory.create(name="Shimano", slug="shimano")
    for _ in range(3):
        _stocked_product(brand=shimano)
    with django_assert_num_queries(7):
        client.get(LISTING, {"brand": "shimano"})

    for _ in range(20):
        _stocked_product(brand=shimano)
    with django_assert_num_queries(7):
        client.get(LISTING, {"brand": "shimano"})


def test_the_listing_keeps_its_query_count_flat_under_a_price_filter(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    for _ in range(3):
        _stocked_product()
    with django_assert_num_queries(6):
        client.get(LISTING, {"price_min": "1", "price_max": "999999"})

    for _ in range(20):
        _stocked_product()
    with django_assert_num_queries(6):
        client.get(LISTING, {"price_min": "1", "price_max": "999999"})


def test_the_listing_keeps_its_query_count_flat_under_the_in_stock_filter(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    for _ in range(3):
        _stocked_product()
    with django_assert_num_queries(6):
        client.get(LISTING, {"in_stock": "on"})

    for _ in range(20):
        _stocked_product()
    with django_assert_num_queries(6):
        client.get(LISTING, {"in_stock": "on"})


def test_an_htmx_request_answers_with_the_grid_alone(client: Client) -> None:
    _stocked_product()

    body = client.get(LISTING, headers={"hx-request": "true"}).content.decode()

    assert 'id="product-results"' in body
    assert "site-header" not in body
    assert "<html" not in body


def test_a_history_restore_answers_with_the_whole_page(client: Client) -> None:
    """htmx replaces the entire body from a restore, so a fragment would erase the shell."""
    _stocked_product()

    body = client.get(
        LISTING,
        headers={"hx-request": "true", "hx-history-restore-request": "true"},
    ).content.decode()

    assert "site-header" in body
    assert 'id="product-results"' in body


def test_the_listing_keeps_htmx_out_of_the_history_cache(client: Client) -> None:
    """A DOM snapshot cannot carry the value of a form control.

    Restoring one puts the sort select back on whatever the server first rendered while
    the grid below it stays sorted the way the customer left it. Refusing the snapshot
    costs a request on the back button and the view answers it with the whole page.
    """
    assert 'hx-history="false"' in client.get(LISTING).content.decode()


def test_htmx_is_told_not_to_carry_style_attributes_across_a_swap(client: Client) -> None:
    """Settling the style attribute writes back inline what Alpine hid, and CSP refuses it.

    htmx copies the settle-able attributes of an element it is replacing onto the
    replacement, and display:none written by x-show is one of them. Reinserting it as an
    attribute is blocked by style-src 'self' -- silently, as far as the page is
    concerned, leaving the navigation and the filter panel stuck open after a restore.
    """
    body = client.get(LISTING).content.decode()

    assert '"attributesToSettle":["class","width","height"]' in body


def test_the_same_query_string_gives_the_same_result_with_and_without_htmx(
    client: Client,
) -> None:
    """The page is a plain GET form and plain links; htmx only saves the reload."""
    shimano = BrandFactory.create(name="Shimano", slug="shimano")
    wanted = _stocked_product(brand=shimano, price="700.00")
    _stocked_product(price="9000.00")
    query = {"brand": "shimano", "price_max": "1000", "sort": "price_asc"}

    plain = client.get(LISTING, query)
    swapped = client.get(LISTING, query, headers={"hx-request": "true"})

    assert _listed_ids(plain) == [wanted.pk]
    assert _listed_ids(swapped) == _listed_ids(plain)


def test_the_form_and_the_pagination_work_without_javascript(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ProductListView, "paginate_by", 2)
    for _ in range(5):
        _stocked_product()

    body = client.get(LISTING).content.decode()

    assert 'method="get"' in body
    assert f'action="{LISTING}"' in body
    assert 'href="?page=2"' in body


def test_an_empty_result_says_what_to_do_about_it(client: Client) -> None:
    _stocked_product(price="9000.00")

    body = client.get(LISTING, {"price_max": "10"}).content.decode()

    assert "Nothing here matches those filters" in body
    assert f'href="{LISTING}"' in body


def test_the_site_navigation_points_at_the_category_pages(client: Client) -> None:
    CategoryFactory.create(name="Reels", slug="reels")

    body = client.get("/en/").content.decode()

    assert reverse("catalog:category", args=["reels"]) in body
    assert reverse("catalog:product-list") in body
    assert 'href="#"' not in body


def test_no_filter_section_opens_without_a_filter_applied(client: Client) -> None:
    body = client.get(LISTING).content.decode()

    assert not _filter_section_open(body, "Price, ₴")
    assert not _filter_section_open(body, "Brand")
    assert not _filter_section_open(body, "Availability")


def test_the_price_section_opens_when_a_price_filter_is_applied(client: Client) -> None:
    body = client.get(LISTING, {"price_min": "100"}).content.decode()

    assert _filter_section_open(body, "Price, ₴")
    assert not _filter_section_open(body, "Brand")
    assert not _filter_section_open(body, "Availability")


def test_the_price_section_opens_when_the_form_rejects_an_invalid_price(client: Client) -> None:
    """The section holding the value has to stay visible, or the rejection is invisible too."""
    body = client.get(LISTING, {"price_min": "not-a-number"}).content.decode()

    assert _filter_section_open(body, "Price, ₴")


def test_the_brand_section_opens_when_a_brand_filter_is_applied(client: Client) -> None:
    BrandFactory.create(name="Shimano", slug="shimano")

    body = client.get(LISTING, {"brand": "shimano"}).content.decode()

    assert _filter_section_open(body, "Brand")
    assert not _filter_section_open(body, "Price, ₴")


def test_the_availability_section_opens_when_the_in_stock_box_is_ticked(client: Client) -> None:
    body = client.get(LISTING, {"in_stock": "on"}).content.decode()

    assert _filter_section_open(body, "Availability")
    assert not _filter_section_open(body, "Price, ₴")


def test_an_unticked_availability_box_leaves_its_section_closed(client: Client) -> None:
    """The same trap keep_only_in_stock guards against: "" cleans to False, not open."""
    body = client.get(LISTING, {"in_stock": ""}).content.decode()

    assert not _filter_section_open(body, "Availability")


def test_the_listing_query_count_does_not_grow_with_the_number_of_categories(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    """The sidebar's category tree is one query for the whole tree, not one per branch."""
    _stocked_product()
    with django_assert_num_queries(6):
        client.get(LISTING)

    for index in range(5):
        root = CategoryFactory.create(name=f"Root {index}")
        for child_index in range(3):
            CategoryFactory.create(name=f"Root {index} child {child_index}", parent=root)
    with django_assert_num_queries(6):
        client.get(LISTING)
