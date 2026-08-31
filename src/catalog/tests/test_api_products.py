"""GET /api/products/ and /api/products/<id>/: task 5.2's product resource.

Both actions are read-only over catalog.selectors, the exact selectors
catalog.views' own pages already read through -- see the module docstring in
catalog.api.views. What this file checks is specific to the API surface itself: the
table of verbs techtask 3.7 promises, that a price is a JSON string rather than a
float, that the list stays open to anyone, and that its query count does not grow with
the catalogue.
"""

from decimal import Decimal
from typing import Any

import pytest
from pytest_django.fixtures import DjangoAssertNumQueries
from rest_framework.test import APIClient

from catalog.models import ProductVariant
from catalog.tests.factories import BrandFactory, ProductFactory, ProductVariantFactory
from inventory.models import MovementKind
from inventory.services import record_movement

pytestmark = pytest.mark.django_db

PRODUCTS_URL = "/api/products/"


def _product_with_variant(**variant_kwargs: Any) -> ProductVariant:
    variant = ProductVariantFactory.create(**variant_kwargs)
    record_movement(variant, MovementKind.RECEIPT, 5)
    return variant


def test_the_list_answers_without_authentication() -> None:
    _product_with_variant()

    response = APIClient().get(PRODUCTS_URL)

    assert response.status_code == 200


def test_the_list_is_paginated() -> None:
    for _ in range(3):
        _product_with_variant()

    response = APIClient().get(PRODUCTS_URL)

    assert set(response.data) == {"count", "next", "previous", "results"}
    assert response.data["count"] == 3


def test_a_price_in_the_list_is_a_json_string_not_a_number() -> None:
    _product_with_variant(price=Decimal("2450.00"))

    response = APIClient().get(PRODUCTS_URL)

    price = response.data["results"][0]["price"]
    assert isinstance(price, str)
    assert price == "2450.00"


def test_the_detail_carries_its_variants_and_their_prices_as_strings() -> None:
    variant = _product_with_variant(price=Decimal("999.99"))

    response = APIClient().get(f"{PRODUCTS_URL}{variant.product_id}/")

    assert response.status_code == 200
    assert response.data["variants"][0]["sku"] == variant.sku
    assert response.data["variants"][0]["price"] == "999.99"
    assert isinstance(response.data["variants"][0]["price"], str)


def test_an_unknown_product_answers_404() -> None:
    response = APIClient().get(f"{PRODUCTS_URL}999999/")

    assert response.status_code == 404


def test_an_inactive_product_answers_404_the_same_as_the_storefront() -> None:
    variant = _product_with_variant()
    variant.product.is_active = False
    variant.product.save(update_fields=["is_active"])

    response = APIClient().get(f"{PRODUCTS_URL}{variant.product_id}/")

    assert response.status_code == 404


def test_filtering_by_brand_narrows_the_list() -> None:
    wanted_brand = BrandFactory.create(slug="favourite-brand")
    wanted = ProductFactory.create(brand=wanted_brand)
    ProductVariantFactory.create(product=wanted)
    other = ProductFactory.create()
    ProductVariantFactory.create(product=other)

    response = APIClient().get(PRODUCTS_URL, {"brand": "favourite-brand"})

    names = [row["name"] for row in response.data["results"]]
    assert names == [wanted.name]


def test_in_stock_filter_excludes_a_product_with_nothing_on_the_shelf() -> None:
    stocked = _product_with_variant()
    ProductVariantFactory.create()  # no stock movement recorded

    response = APIClient().get(PRODUCTS_URL, {"in_stock": "true"})

    names = [row["name"] for row in response.data["results"]]
    assert names == [stocked.product.name]


def test_search_finds_a_product_by_name() -> None:
    findable = ProductFactory.create(
        name="Carbon feeder rod 390cm", description="Three-piece carbon blank, three quiver tips."
    )
    ProductVariantFactory.create(product=findable)
    ProductFactory.create(
        name="Spinning reel 4000", description="Front drag spinning reel, aluminium spool."
    )

    response = APIClient().get(PRODUCTS_URL, {"q": "feeder rod"})

    names = [row["name"] for row in response.data["results"]]
    assert names == [findable.name]


def test_a_search_with_no_matches_answers_an_empty_page_not_an_error() -> None:
    response = APIClient().get(PRODUCTS_URL, {"q": "no such tackle at all"})

    assert response.status_code == 200
    assert response.data["results"] == []


def test_the_list_query_count_does_not_grow_with_the_catalogue(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    for _ in range(3):
        _product_with_variant()
    with django_assert_num_queries(3):
        APIClient().get(PRODUCTS_URL)

    for _ in range(20):
        _product_with_variant()
    with django_assert_num_queries(3):
        APIClient().get(PRODUCTS_URL)
