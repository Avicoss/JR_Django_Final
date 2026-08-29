from decimal import Decimal

import pytest
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils.translation import activate
from pytest_django.fixtures import DjangoAssertNumQueries

from catalog.context_processors import storefront_categories
from catalog.tests.factories import (
    CategoryFactory,
    ProductFactory,
    ProductImageFactory,
    ProductVariantFactory,
)
from catalog.views import HomeView
from inventory.models import MovementKind
from inventory.services import record_movement

pytestmark = pytest.mark.django_db


def _product_on_the_shelf(quantity: int = 5, **kwargs: object) -> None:
    product = ProductFactory.create(**kwargs)
    variant = ProductVariantFactory.create(product=product)
    ProductImageFactory.create(product=product)
    if quantity:
        record_movement(variant=variant, kind=MovementKind.RECEIPT, quantity=quantity)


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_the_home_page_answers_under_every_language_prefix(client: Client, language: str) -> None:
    _product_on_the_shelf()

    response = client.get(f"/{language}/")

    assert response.status_code == 200
    assert response.headers["Content-Language"] == language


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_the_home_page_shows_products_from_the_catalogue(client: Client, language: str) -> None:
    activate(language)
    product = ProductFactory.create(name="Feeder rod Mistral 360")
    ProductVariantFactory.create(product=product, price=Decimal("2450.00"))
    image = ProductImageFactory.create(product=product, alt_text="Mistral 360 on the bank")

    body = client.get(f"/{language}/").content.decode()

    assert "Feeder rod Mistral 360" in body
    assert image.image.url in body


def test_a_product_without_stock_is_shown_as_sold_out(client: Client) -> None:
    """The badge follows the ledger, not the existence of a variant."""
    _product_on_the_shelf(quantity=0, name="Sold out spool")

    body = client.get("/en/").content.decode()

    assert "Out of stock" in body
    assert "In stock" not in body


def test_the_navigation_lists_the_top_level_categories(client: Client) -> None:
    root = CategoryFactory.create(name="Spinning fishing")
    CategoryFactory.create(name="Reels", parent=root)

    body = client.get("/en/").content.decode()

    assert "Spinning fishing" in body
    assert "Reels" not in body


def test_the_navigation_does_not_depend_on_the_view_supplying_it(client: Client) -> None:
    """It comes from a context processor, so a view cannot forget it into an empty menu."""
    CategoryFactory.create(name="Spinning fishing")

    assert "storefront_categories" not in HomeView().get_context_data()
    assert "Spinning fishing" in client.get("/en/").content.decode()


def test_the_navigation_costs_nothing_on_a_page_that_never_renders_it(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    """The processor runs for every render in the project, the admin included."""
    CategoryFactory.create(name="Spinning fishing")

    with django_assert_num_queries(0):
        storefront_categories(RequestFactory().get("/"))


def test_the_home_page_keeps_its_query_count_flat_as_products_are_added(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    """A card reads brand, category, price, availability and an image, all prefetched."""
    for _ in range(4):
        _product_on_the_shelf()

    with django_assert_num_queries(4):
        client.get("/en/")


def test_the_switcher_posts_the_path_without_its_language_prefix(client: Client) -> None:
    _product_on_the_shelf()

    body = client.get("/uk/").content.decode()

    assert 'name="next" value="/"' in body


def test_changing_language_lands_on_the_same_page_whatever_the_browser_asked_for(
    client: Client,
) -> None:
    """The case the prefix has to be stripped for, written down so it cannot come back.

    set_language translates `next` by resolving it, and it resolves under the language
    the POST arrived in. A browser reading /uk/ while sending Accept-Language: ru hands
    it a path that does not resolve, and the redirect goes back to Ukrainian.
    """
    russian_browser = {"accept-language": "ru-RU,ru;q=0.9"}

    switched = client.post(
        reverse("set_language"), {"language": "ru", "next": "/"}, headers=russian_browser
    )
    landed = client.get("/", headers=russian_browser)

    assert switched.headers["Location"] == "/"
    assert landed.headers["Location"] == "/ru/"


def test_the_shell_loads_the_csp_build_of_alpine(client: Client) -> None:
    """The standard build needs 'unsafe-eval'; swapping it back in would break the page."""
    body = client.get("/uk/").content.decode()

    assert "alpine-csp" in body
