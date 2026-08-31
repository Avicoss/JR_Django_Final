"""A customer can reach a product page by clicking, from every page that lists one.

This is the test that was missing, and its absence is why the catalogue was unreachable
for the whole of the project. The product card carried no link at all: it was written
before the product page existed, said so in a comment, and nobody came back once the page
was built. Every other test opens a product page through `reverse()` -- by an address it
already knows -- so not one of them ever asked whether a customer could get there.

What this pins is the path, not the markup: a listing offers a link to a product, and that
link answers. A card redesigned around an image or a whole-card anchor keeps passing; a
card that stops leading anywhere does not.
"""

from decimal import Decimal
from re import findall
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse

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

# English, so the assertions below read in the language they are written in (section 10).
HOME = "/en/"
LISTING = "/en/products/"
SEARCH = "/en/search/"


def _stocked_product(**kwargs: Any) -> Product:
    product: Product = ProductFactory.create(**kwargs)
    variant = ProductVariantFactory.create(product=product, price=Decimal("1000.00"))
    ProductImageFactory.create(product=product)
    record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=5)
    return product


def _product_links(client: Client, url: str, **query: str) -> list[str]:
    response = client.get(url, query)
    assert response.status_code == 200, f"{url} answered {response.status_code}"
    # Whatever element carries it: what matters is that an address to a product page is
    # somewhere in the page a customer is looking at.
    return findall(r'href="(/en/product/[^"]+)"', response.content.decode())


def test_the_home_page_leads_to_a_product(client: Client) -> None:
    _stocked_product(name_en="Reel that must be reachable")

    assert _product_links(client, HOME)


def test_the_catalogue_listing_leads_to_a_product(client: Client) -> None:
    _stocked_product(name_en="Reel that must be reachable")

    assert _product_links(client, LISTING)


def test_a_category_page_leads_to_a_product(client: Client) -> None:
    category = CategoryFactory.create(name_en="Reels")
    _stocked_product(name_en="Reel that must be reachable", category=category)

    assert _product_links(client, f"/en/category/{category.slug}/")


def test_search_results_lead_to_a_product(client: Client) -> None:
    _stocked_product(name_en="Distinctive stradic reel")

    assert _product_links(client, SEARCH, q="stradic")


def test_the_link_a_listing_offers_actually_answers(client: Client) -> None:
    """A link is only a link if what it points at exists.

    Following it rather than matching its shape is what makes this survive a change to
    how the address is built -- a slug scheme, a language prefix, a moved route.
    """
    product = _stocked_product(name_en="Reel that must be reachable")

    links = _product_links(client, LISTING)

    assert reverse("catalog:product-detail", args=[product.slug]) in links
    for link in links:
        assert client.get(link).status_code == 200, link
