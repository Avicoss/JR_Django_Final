from decimal import Decimal
from typing import Any

import pytest
from django.template.defaultfilters import floatformat
from django.test import Client
from pytest_django.fixtures import DjangoAssertNumQueries

from catalog.models import Product
from catalog.tests.factories import (
    CategoryFactory,
    ProductFactory,
    ProductImageFactory,
    ProductVariantFactory,
)
from inventory.models import MovementKind
from inventory.services import record_movement

pytestmark = pytest.mark.django_db


def _price_label(price: Decimal) -> str:
    # The bytes a browser without JavaScript actually receives: partials/product_card.html
    # and catalog/product_detail.html both spell the price as entities, not as the
    # literal characters storefront.js later swaps in through the data island.
    return f"{floatformat(price, '0g')}&nbsp;&#8372;"


def _product_with_variant(quantity: int = 5, **kwargs: Any) -> tuple[Product, Any]:
    product = ProductFactory.create(**kwargs)
    variant = ProductVariantFactory.create(product=product)
    ProductImageFactory.create(product=product)
    if quantity:
        record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=quantity)
    return product, variant


def _url(slug: str, language: str = "en") -> str:
    return f"/{language}/product/{slug}/"


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_the_page_answers_under_every_language_prefix(client: Client, language: str) -> None:
    product = ProductFactory.create(
        slug="yo-zuri-crystal-minnow",
        name_uk="Воблер Yo-Zuri Crystal Minnow",
        name_ru="Воблер Yo-Zuri Crystal Minnow RU",
        name_en="Yo-Zuri Crystal Minnow lure",
    )
    variant = ProductVariantFactory.create(product=product)
    record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=5)

    response = client.get(_url("yo-zuri-crystal-minnow", language))

    assert response.status_code == 200
    assert response.headers["Content-Language"] == language


@pytest.mark.parametrize(
    ("language", "expected_name"),
    [("uk", "Волосінь"), ("ru", "Леска"), ("en", "Fishing line")],
)
def test_the_page_content_switches_with_the_language(
    client: Client, language: str, expected_name: str
) -> None:
    product = ProductFactory.create(
        slug="sufix-invisiline", name_uk="Волосінь", name_ru="Леска", name_en="Fishing line"
    )
    variant = ProductVariantFactory.create(product=product)
    record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=5)

    body = client.get(_url("sufix-invisiline", language)).content.decode()

    assert expected_name in body


def test_a_product_with_several_variants_lists_every_variant_name(client: Client) -> None:
    product = ProductFactory.create(slug="multi-variant-lure")
    for index in range(3):
        variant = ProductVariantFactory.create(
            product=product, sku=f"MULTI-{index}", name=f"Size {index}", price=Decimal("100.00")
        )
        record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=5)

    response = client.get(_url("multi-variant-lure"))

    assert response.status_code == 200
    body = response.content.decode()
    for index in range(3):
        assert f"Size {index}" in body


def test_an_inactive_product_has_no_page(client: Client) -> None:
    product, _variant = _product_with_variant(slug="retired-rod", is_active=False)

    assert client.get(_url(product.slug)).status_code == 404


def test_an_unknown_slug_is_not_a_page(client: Client) -> None:
    assert client.get(_url("no-such-product")).status_code == 404


def test_without_a_variant_parameter_a_variant_in_stock_is_selected_by_default(
    client: Client,
) -> None:
    product = ProductFactory.create(slug="two-variant-hook")
    sold_out = ProductVariantFactory.create(
        product=product, sku="HOOK-SOLD-OUT", name="Size 4", price=Decimal("50.00")
    )
    in_stock = ProductVariantFactory.create(
        product=product, sku="HOOK-IN-STOCK", name="Size 6", price=Decimal("75.00")
    )
    record_movement(variant=sold_out, kind=MovementKind.RECEIPT, quantity=1)
    record_movement(variant=sold_out, kind=MovementKind.RESERVATION, quantity=1)
    record_movement(variant=in_stock, kind=MovementKind.RECEIPT, quantity=3)

    body = client.get(_url("two-variant-hook")).content.decode()

    assert _price_label(Decimal("75.00")) in body
    assert _price_label(Decimal("50.00")) not in body


def test_the_variant_parameter_selects_that_variant(client: Client) -> None:
    product = ProductFactory.create(slug="two-priced-lure")
    cheap = ProductVariantFactory.create(
        product=product, sku="LURE-CHEAP", name="7 cm", price=Decimal("120.00")
    )
    pricey = ProductVariantFactory.create(
        product=product, sku="LURE-PRICEY", name="12 cm", price=Decimal("340.00")
    )
    for variant in (cheap, pricey):
        record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=5)

    # Two full server responses, each answering the ?variant= it was asked for --
    # the no-JavaScript path the whole feature has to work through first.
    cheap_body = client.get(_url("two-priced-lure"), {"variant": "LURE-CHEAP"}).content.decode()
    pricey_body = client.get(_url("two-priced-lure"), {"variant": "LURE-PRICEY"}).content.decode()

    assert _price_label(Decimal("120.00")) in cheap_body
    assert _price_label(Decimal("340.00")) not in cheap_body
    assert _price_label(Decimal("340.00")) in pricey_body
    assert _price_label(Decimal("120.00")) not in pricey_body


def test_a_variant_sku_that_does_not_exist_falls_back_without_error(client: Client) -> None:
    product, variant = _product_with_variant(slug="lonely-spinner")

    response = client.get(_url("lonely-spinner"), {"variant": "does-not-exist"})

    assert response.status_code == 200
    assert _price_label(variant.price) in response.content.decode()


def test_a_sku_belonging_to_another_product_is_ignored(client: Client) -> None:
    other_product = ProductFactory.create(slug="other-product")
    other_variant = ProductVariantFactory.create(
        product=other_product, sku="OTHER-SKU", price=Decimal("999.00")
    )
    record_movement(variant=other_variant, kind=MovementKind.RECEIPT, quantity=5)

    this_product = ProductFactory.create(slug="this-product")
    this_variant = ProductVariantFactory.create(
        product=this_product, sku="THIS-SKU", price=Decimal("111.00")
    )
    record_movement(variant=this_variant, kind=MovementKind.RECEIPT, quantity=5)

    response = client.get(_url("this-product"), {"variant": other_variant.sku})

    assert response.status_code == 200
    body = response.content.decode()
    assert _price_label(this_variant.price) in body
    assert _price_label(other_variant.price) not in body


def test_breadcrumbs_list_every_ancestor_in_order(client: Client) -> None:
    root = CategoryFactory.create(name="Rods", slug="rods")
    feeder = CategoryFactory.create(name="Feeder rods", slug="feeder-rods", parent=root)
    quiver = CategoryFactory.create(name="Quiver tips", slug="quiver-tips", parent=feeder)
    product, _variant = _product_with_variant(slug="tip-2oz", category=quiver)

    body = client.get(_url("tip-2oz")).content.decode()

    assert body.index("Rods") < body.index("Feeder rods") < body.index("Quiver tips")


def test_a_variant_with_zero_on_hand_stock_renders_as_out_of_stock(client: Client) -> None:
    product = ProductFactory.create(slug="empty-shelf-lure")
    variant = ProductVariantFactory.create(product=product, sku="EMPTY-SHELF")
    record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=2)
    record_movement(variant=variant, kind=MovementKind.RESERVATION, quantity=2)
    record_movement(variant=variant, kind=MovementKind.SHIPMENT, quantity=2)

    body = client.get(_url("empty-shelf-lure")).content.decode()

    assert "Out of stock" in body
    assert "In stock" not in body


def test_a_variant_with_no_stock_record_at_all_renders_as_out_of_stock(client: Client) -> None:
    """The ledger has never been touched for this variant -- no row, not a zero one."""
    product = ProductFactory.create(slug="never-stocked-lure")
    ProductVariantFactory.create(product=product, sku="NEVER-STOCKED")

    response = client.get(_url("never-stocked-lure"))

    assert response.status_code == 200
    assert "Out of stock" in response.content.decode()


def test_images_render_in_the_order_the_model_defines(client: Client) -> None:
    product = ProductFactory.create(slug="three-photo-jig")
    variant = ProductVariantFactory.create(product=product)
    record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=5)
    ProductImageFactory.create(product=product, alt_text="Third photo", sort_order=2)
    ProductImageFactory.create(product=product, alt_text="First photo", sort_order=0)
    ProductImageFactory.create(product=product, alt_text="Second photo", sort_order=1)

    body = client.get(_url("three-photo-jig")).content.decode()

    assert body.index("First photo") < body.index("Second photo") < body.index("Third photo")


def test_the_query_count_does_not_grow_with_the_number_of_variants_or_images(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    # A branch two levels deep, so the breadcrumb ancestor query actually runs: a root
    # category short-circuits to an empty queryset without touching the database.
    root = CategoryFactory.create(name="Lures")
    branch = CategoryFactory.create(name="Spinners", parent=root)
    product = ProductFactory.create(slug="query-budget-lure", category=branch)
    variant = ProductVariantFactory.create(product=product)
    record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=5)
    ProductImageFactory.create(product=product)

    # Six, not five: task 4.3 added the reviews section, which the product page renders
    # through reviews.templatetags.product_reviews. Even with no review to show it
    # still pages an empty list, and Paginator's own count is the sixth query -- flat
    # regardless of how many reviews exist, which test_the_query_count_does_not_grow_
    # with_the_number_of_reviews in reviews/tests/test_product_page.py is what proves.
    with django_assert_num_queries(6):
        client.get(_url("query-budget-lure"))

    for index in range(6):
        extra_variant = ProductVariantFactory.create(product=product, sku=f"EXTRA-{index}")
        record_movement(variant=extra_variant, kind=MovementKind.RECEIPT, quantity=1)
        ProductImageFactory.create(product=product)

    with django_assert_num_queries(6):
        client.get(_url("query-budget-lure"))
