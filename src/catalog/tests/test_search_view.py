from decimal import Decimal
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import DjangoAssertNumQueries

from catalog.filters import SEARCH_SORT_CHOICES
from catalog.models import Product
from catalog.tests.factories import (
    BrandFactory,
    ProductFactory,
    ProductImageFactory,
    ProductVariantFactory,
)
from catalog.views import SearchResultsView
from inventory.models import MovementKind
from inventory.services import record_movement

pytestmark = pytest.mark.django_db

SEARCH = "/en/search/"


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


def _walk_every_page(client: Client, query: dict[str, str]) -> list[int]:
    """See test_catalog_listing._walk_every_page: the same rewrite-between-pages check,
    applied to a search result instead of the plain listing."""
    collected: list[int] = []
    page = 1
    while True:
        response = client.get(SEARCH, {**query, "page": str(page)})
        assert response.status_code == 200
        collected += _listed_ids(response)
        Product.objects.filter(pk=collected[-1]).update(description_en="rewritten between pages")
        if not response.context["page_obj"].has_next():
            return collected
        page += 1


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_the_search_page_answers_under_every_language_prefix(client: Client, language: str) -> None:
    _stocked_product(
        name_uk="Котушка Shimano Stradic",
        name_ru="Катушка Shimano Stradic",
        name_en="Shimano Stradic reel",
    )
    term = {"uk": "котушка", "ru": "катушка", "en": "reel"}[language]

    response = client.get(f"/{language}/search/", {"q": term})

    assert response.status_code == 200
    assert response.headers["Content-Language"] == language
    assert len(_listed_ids(response)) == 1


def test_a_word_from_the_description_finds_the_product(client: Client) -> None:
    product = _stocked_product(
        name_en="Braided line",
        description_en="Ideal for feeder fishing in fast current.",
    )

    response = client.get(SEARCH, {"q": "feeder"})

    assert _listed_ids(response) == [product.pk]


def test_the_default_sort_is_relevance_not_newest(client: Client) -> None:
    """The trap the task warns about: search_products already ranks its answer, and the
    catalogue's own default -- newest first -- would silently throw that away."""
    named = _stocked_product(name_en="Feeder rod Shimano Aero X7")
    described = _stocked_product(
        name_en="Daiwa Ninja spinning rod",
        description_en="A universal blank, also fine for feeder fishing.",
    )
    # Reversed timestamps: "newest first" would answer with these in the opposite
    # order to relevance, so a leak of the catalogue's default ordering shows up here.
    Product.objects.filter(pk=named.pk).update(created_at="2026-01-01T09:00:00+02:00")
    Product.objects.filter(pk=described.pk).update(created_at="2026-02-01T09:00:00+02:00")

    response = client.get(SEARCH, {"q": "feeder"})

    assert _listed_ids(response) == [named.pk, described.pk]
    assert response.context["product_filter"].form["sort"].value() == "relevance"


def test_an_explicit_sort_still_applies_over_search_results(client: Client) -> None:
    cheap = _stocked_product(name_en="Shimano reel", price="100.00")
    dear = _stocked_product(name_en="Daiwa reel", price="900.00")

    ascending = client.get(SEARCH, {"q": "reel", "sort": "price_asc"})
    descending = client.get(SEARCH, {"q": "reel", "sort": "price_desc"})

    assert _listed_ids(ascending) == [cheap.pk, dear.pk]
    assert _listed_ids(descending) == [dear.pk, cheap.pk]


def test_the_fallback_pass_is_marked_in_the_interface(client: Client) -> None:
    product = _stocked_product(name_en="Shimano Stradic FL reel")

    exact = client.get(SEARCH, {"q": "stradic"})
    typo = client.get(SEARCH, {"q": "stradik"})

    assert exact.context["is_fallback"] is False
    assert typo.context["is_fallback"] is True
    assert _listed_ids(exact) == [product.pk]
    assert _listed_ids(typo) == [product.pk]

    exact_body = exact.content.decode()
    typo_body = typo.content.decode()
    assert "maybe you meant" not in exact_body.lower()
    assert "maybe you meant" in typo_body.lower()


def test_a_blank_query_does_not_return_the_whole_catalogue(client: Client) -> None:
    _stocked_product()
    _stocked_product()

    response = client.get(SEARCH)

    assert response.status_code == 200
    assert _listed_ids(response) == []
    assert "Start typing" in response.content.decode()


def test_nothing_found_is_a_meaningful_page_not_an_empty_one(client: Client) -> None:
    _stocked_product(name_en="Shimano Stradic reel")

    response = client.get(SEARCH, {"q": "qzxjkvwplt"})

    assert response.status_code == 200
    body = response.content.decode()
    assert "Nothing found" in body
    assert reverse("catalog:product-list") in body


def test_a_search_narrowed_to_nothing_by_a_filter_still_names_the_search(client: Client) -> None:
    """Different from finding nothing: the search matched, the price range did not."""
    _stocked_product(name_en="Shimano Stradic reel", price="9000.00")

    response = client.get(SEARCH, {"q": "reel", "price_max": "10"})

    assert response.status_code == 200
    body = response.content.decode()
    assert "Nothing here matches those filters" in body
    assert "Nothing found" not in body


def test_the_price_filter_narrows_search_results(client: Client) -> None:
    cheap = _stocked_product(name_en="Shimano Stradic reel", price="200.00")
    _stocked_product(name_en="Shimano Twin Power reel", price="9000.00")

    response = client.get(SEARCH, {"q": "reel", "price_max": "1000"})

    assert _listed_ids(response) == [cheap.pk]


def test_the_brand_filter_narrows_search_results(client: Client) -> None:
    shimano = BrandFactory.create(name="Shimano", slug="shimano")
    daiwa = BrandFactory.create(name="Daiwa", slug="daiwa")
    wanted = _stocked_product(name_en="Shimano Stradic reel", brand=shimano)
    _stocked_product(name_en="Daiwa Certate reel", brand=daiwa)

    response = client.get(SEARCH, {"q": "reel", "brand": "shimano"})

    assert _listed_ids(response) == [wanted.pk]


def test_the_availability_filter_narrows_search_results(client: Client) -> None:
    on_the_shelf = _stocked_product(name_en="Shimano Stradic reel", quantity=4)
    _stocked_product(name_en="Shimano Twin Power reel", quantity=0)

    response = client.get(SEARCH, {"q": "reel", "in_stock": "on"})

    assert _listed_ids(response) == [on_the_shelf.pk]


@pytest.mark.parametrize("sort", [key for key, _label in SEARCH_SORT_CHOICES])
def test_every_search_sort_paginates_completely(
    client: Client, monkeypatch: pytest.MonkeyPatch, sort: str
) -> None:
    monkeypatch.setattr(SearchResultsView, "paginate_by", 4)
    for _ in range(11):
        _stocked_product(name_en="Shimano Stradic reel", price="1000.00", quantity=0)
    Product.objects.update(created_at="2026-01-01T09:00:00+02:00")
    expected = set(Product.objects.values_list("pk", flat=True))

    collected = _walk_every_page(client, {"q": "reel", "sort": sort})

    assert len(collected) == len(expected)
    assert set(collected) == expected


def test_an_inactive_product_is_not_found(client: Client) -> None:
    _stocked_product(name_en="Shimano Stradic reel", is_active=False)

    response = client.get(SEARCH, {"q": "reel"})

    assert _listed_ids(response) == []


@pytest.mark.parametrize(
    "term",
    [
        "   ",
        "a" * 5000,
        "%%%'; DROP TABLE catalog_product; --",
        "😀🎣" * 50,
        "\t\n\r",
    ],
)
def test_an_unusual_query_does_not_break_the_page(client: Client, term: str) -> None:
    response = client.get(SEARCH, {"q": term})

    assert response.status_code == 200


def test_the_search_page_is_not_indexable(client: Client) -> None:
    _stocked_product(name_en="Shimano Stradic reel")

    body = client.get(SEARCH, {"q": "reel"}).content.decode()

    assert '<meta name="robots" content="noindex, nofollow">' in body


def test_the_search_page_keeps_a_flat_query_count_as_the_catalogue_grows(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    # One more than the plain catalogue listing's six: search_products' own exists()
    # check for the full-text pass. has_any_matches skips a second one when this branch
    # is what found the match -- see test_a_fallback_search_costs_one_more_query.
    for _ in range(3):
        _stocked_product(name_en="Shimano Stradic reel")
    with django_assert_num_queries(6):
        client.get(SEARCH, {"q": "reel"})

    for _ in range(20):
        _stocked_product(name_en="Shimano Stradic reel")
    with django_assert_num_queries(6):
        client.get(SEARCH, {"q": "reel"})


def test_a_fallback_search_costs_one_more_query(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    """The one case has_any_matches cannot answer from is_fallback alone: the trigram
    pass ran and might still have found nothing, so it has to be asked."""
    _stocked_product(name_en="Shimano Stradic reel")

    with django_assert_num_queries(7):
        client.get(SEARCH, {"q": "shimanoo"})


def test_search_filters_and_pagination_work_without_javascript(client: Client) -> None:
    body = client.get(SEARCH, {"q": "reel"}).content.decode()

    assert 'method="get"' in body
    assert 'name="q"' in body
