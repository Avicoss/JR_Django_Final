"""The add-to-cart control a listing card offers, and when it offers none.

ADR 0009: a variant is what a customer buys, not a product. A card whose product has
exactly one active variant, in stock, can add it directly, quantity one, over the same
endpoint the product page posts to (cart:add) -- no second view. A card with more than
one active variant has nowhere on itself to choose which one, and offers a way through
to the product page instead of a control that cannot know what to add. Either way, an
out-of-stock product offers no add control: the badge already says so.
"""

from decimal import Decimal
from re import findall
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse

from catalog.models import Product, ProductVariant
from catalog.tests.factories import ProductFactory, ProductImageFactory, ProductVariantFactory
from inventory.models import MovementKind
from inventory.services import record_movement

pytestmark = pytest.mark.django_db

LISTING = "/en/products/"
CHOOSE_HINT = "Choose a variant on the product page"


def _stocked_product(quantity: int = 5, **kwargs: Any) -> tuple[Product, ProductVariant]:
    product: Product = ProductFactory.create(**kwargs)
    variant = ProductVariantFactory.create(product=product, price=Decimal("1000.00"))
    ProductImageFactory.create(product=product)
    if quantity:
        record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=quantity)
    return product, variant


def test_a_single_variant_in_stock_card_offers_an_add_control(client: Client) -> None:
    _product, variant = _stocked_product()

    body = client.get(LISTING).content.decode()

    assert f'name="sku" value="{variant.sku}"' in body
    assert f'action="{reverse("cart:add")}"' in body
    assert CHOOSE_HINT not in body


def test_a_multi_variant_card_offers_the_choose_hint_instead_of_a_button(
    client: Client,
) -> None:
    product, variant = _stocked_product()
    ProductVariantFactory.create(product=product, price=Decimal("1200.00"))

    body = client.get(LISTING).content.decode()

    assert f'name="sku" value="{variant.sku}"' not in body
    assert f'action="{reverse("cart:add")}"' not in body
    assert CHOOSE_HINT in body


def test_an_out_of_stock_single_variant_card_offers_no_add_control(client: Client) -> None:
    _product, variant = _stocked_product(quantity=0)

    body = client.get(LISTING).content.decode()

    assert f'value="{variant.sku}"' not in body
    assert CHOOSE_HINT not in body


def test_an_out_of_stock_multi_variant_card_offers_no_choose_hint_either(
    client: Client,
) -> None:
    """Stock overrides both branches: nothing on a sold-out product can be added."""
    product, _variant = _stocked_product(quantity=0)
    ProductVariantFactory.create(product=product, price=Decimal("1200.00"))

    body = client.get(LISTING).content.decode()

    assert CHOOSE_HINT not in body


def test_each_cards_status_region_has_its_own_id(client: Client) -> None:
    """Two single-variant cards on the same page must not share a live region."""
    first, _ = _stocked_product()
    second, _ = _stocked_product()

    body = client.get(LISTING).content.decode()

    assert f'id="add-to-cart-status-{first.pk}"' in body
    assert f'id="add-to-cart-status-{second.pk}"' in body


def test_adding_from_the_listing_puts_the_rendered_variant_in_the_cart(
    client: Client,
) -> None:
    """The card's own markup, posted exactly as rendered, is a real add.

    The SKU is read back out of the response body rather than off the factory object,
    so this fails the moment the template stops rendering the annotation it is meant to.
    """
    _product, variant = _stocked_product()
    body = client.get(LISTING).content.decode()
    rendered_skus = findall(r'name="sku" value="([^"]+)"', body)
    assert rendered_skus == [variant.sku]

    add = client.post(
        reverse("cart:add"),
        {"sku": rendered_skus[0], "quantity": "1"},
        headers={"hx-request": "true"},
    )
    cart_body = client.get(reverse("cart:detail")).content.decode()

    assert add.status_code == 200
    assert variant.sku in cart_body


def test_the_home_page_card_offers_the_same_add_control(client: Client) -> None:
    """partials/product_card.html is shared with the home page (list_newest_products)."""
    _product, variant = _stocked_product()

    body = client.get("/en/").content.decode()

    assert f'name="sku" value="{variant.sku}"' in body
