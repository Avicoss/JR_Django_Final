from decimal import Decimal

import pytest
from django.template.defaultfilters import floatformat
from django.test import Client
from pytest_django.fixtures import DjangoAssertNumQueries

from cart.models import Cart, CartItem
from cart.services import CART_TOKEN_SESSION_KEY
from cart.tests.test_services import a_variant
from catalog.models import ProductVariant
from catalog.tests.factories import ProductImageFactory
from inventory.models import MovementKind
from inventory.services import record_movement
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

CART_URL = "/en/cart/"
ADD_URL = "/en/cart/add/"
UPDATE_URL = "/en/cart/update/"
REMOVE_URL = "/en/cart/remove/"
HTMX = {"HX-Request": "true"}


def _price_label(amount: Decimal) -> str:
    # The bytes a browser actually receives, built with the filter the template uses so
    # the two cannot drift apart.
    return f"{floatformat(amount, '0g')}&nbsp;&#8372;"


def test_the_cart_page_answers_for_a_visitor_who_has_never_had_one(client: Client) -> None:
    response = client.get(CART_URL)

    assert response.status_code == 200
    assert "Your cart is empty" in response.content.decode()
    # A page that only looks at a cart does not open one, and does not hand out a
    # session cookie to a crawler.
    assert not Cart.objects.exists()


def test_a_cart_survives_several_requests_in_one_session(client: Client) -> None:
    first = a_variant()
    second = a_variant()

    client.post(ADD_URL, {"sku": first.sku, "quantity": 2})
    client.post(ADD_URL, {"sku": second.sku, "quantity": 1})
    response = client.get(CART_URL)

    assert response.status_code == 200
    assert Cart.objects.count() == 1
    assert CartItem.objects.count() == 2
    assert client.session[CART_TOKEN_SESSION_KEY]


def test_another_session_sees_none_of_someone_elses_cart(client: Client) -> None:
    variant = a_variant()
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 2})

    somebody_else = Client()
    response = somebody_else.get(CART_URL)

    assert "Your cart is empty" in response.content.decode()
    assert CART_TOKEN_SESSION_KEY not in somebody_else.session


def test_holding_the_token_is_the_only_way_in_and_it_is_not_in_the_url(client: Client) -> None:
    """The access rule, asserted from the outside.

    A second visitor who knows everything a URL and a page can tell them -- the cart
    address, the SKU, the cart's primary key -- still gets their own empty cart. There
    is no parameter to put a token or an id in, and these are the shapes somebody would
    try first.
    """
    variant = a_variant()
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 2})
    cart = Cart.objects.get()

    somebody_else = Client()
    guesses = [
        f"{CART_URL}?cart={cart.pk}",
        f"{CART_URL}?token={cart.token}",
        f"{CART_URL}{cart.pk}/",
        f"{CART_URL}{cart.token}/",
    ]
    answers = [somebody_else.get(guess) for guess in guesses]

    assert [answer.status_code for answer in answers] == [200, 200, 404, 404]
    assert all(
        "Your cart is empty" in answer.content.decode()
        for answer in answers
        if answer.status_code == 200
    )


@pytest.mark.parametrize("url", [ADD_URL, UPDATE_URL, REMOVE_URL])
def test_a_cart_cannot_be_changed_with_a_get(client: Client, url: str) -> None:
    variant = a_variant()

    response = client.get(url, {"sku": variant.sku, "quantity": "3"})

    assert response.status_code == 405
    assert not CartItem.objects.exists()


def test_a_post_without_a_csrf_token_is_refused() -> None:
    variant = a_variant()
    strict_client = Client(enforce_csrf_checks=True)

    response = strict_client.post(ADD_URL, {"sku": variant.sku, "quantity": 1})

    assert response.status_code == 403
    assert not CartItem.objects.exists()


def test_adding_more_than_the_shelf_holds_says_how_many_are_left(client: Client) -> None:
    variant = a_variant(on_hand=2)

    response = client.post(ADD_URL, {"sku": variant.sku, "quantity": 5}, headers=HTMX)

    assert response.status_code == 200
    assert "Only 2 of this item are left in stock." in response.content.decode()
    assert not CartItem.objects.exists()


def test_adding_something_that_is_not_in_the_catalogue_is_refused(client: Client) -> None:
    response = client.post(ADD_URL, {"sku": "SKU-DOES-NOT-EXIST", "quantity": 1}, headers=HTMX)

    assert response.status_code == 200
    assert "no longer in the catalogue" in response.content.decode()
    assert not CartItem.objects.exists()


def test_a_line_whose_variant_was_withdrawn_renders_as_unavailable(client: Client) -> None:
    variant = a_variant()
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 2})
    ProductVariant.objects.filter(pk=variant.pk).update(is_active=False)

    response = client.get(CART_URL)

    assert response.status_code == 200
    assert "No longer sold" in response.content.decode()


def test_a_line_the_warehouse_can_no_longer_cover_renders_as_unavailable(
    client: Client,
) -> None:
    variant = a_variant(on_hand=5)
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 5})
    # Four of the five are promised to orders placed while this cart sat open.
    record_movement(variant, MovementKind.RESERVATION, 4)

    page = client.get(CART_URL).content.decode()

    assert "cart-line--unavailable" in page
    assert "Only 1 left in stock." in page


def test_the_page_totals_its_lines(client: Client) -> None:
    cheap = a_variant(price=Decimal("100.00"))
    dear = a_variant(price=Decimal("2450.00"))
    client.post(ADD_URL, {"sku": cheap.sku, "quantity": 3})
    client.post(ADD_URL, {"sku": dear.sku, "quantity": 2})

    page = client.get(CART_URL).content.decode()

    # Each line, then the sum of the two, spelled the way the template spells them.
    assert _price_label(Decimal("300")) in page
    assert _price_label(Decimal("4900")) in page
    assert _price_label(Decimal("5200")) in page


def test_the_header_counter_follows_the_cart(client: Client) -> None:
    variant = a_variant()

    empty_page = client.get(CART_URL).content.decode()
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 3})
    filled_page = client.get(CART_URL).content.decode()

    assert "header__cart-count--empty" in empty_page
    assert "header__cart-count--empty" not in filled_page
    assert "3 items in the cart" in filled_page


def test_an_htmx_change_returns_the_panel_and_the_counter_out_of_band(
    client: Client,
) -> None:
    variant = a_variant()
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 2})

    response = client.post(UPDATE_URL, {"sku": variant.sku, "quantity": 4}, headers=HTMX)
    body = response.content.decode()

    assert response.status_code == 200
    assert 'id="cart-panel"' in body
    assert 'hx-swap-oob="true"' in body
    assert CartItem.objects.get().quantity == 4


def test_a_change_without_htmx_redirects_and_leaves_a_message(client: Client) -> None:
    variant = a_variant()
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 1})

    response = client.post(REMOVE_URL, {"sku": variant.sku}, follow=True)

    assert response.redirect_chain == [(CART_URL, 302)]
    assert "Removed from your cart." in response.content.decode()
    assert not CartItem.objects.exists()


def test_a_withdrawn_variant_can_still_be_taken_out_of_the_cart(client: Client) -> None:
    variant = a_variant()
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 1})
    ProductVariant.objects.filter(pk=variant.pk).update(is_active=False)

    client.post(REMOVE_URL, {"sku": variant.sku})

    assert not CartItem.objects.exists()


def test_an_account_carries_its_cart_between_sessions() -> None:
    user = UserFactory.create()
    variant = a_variant()
    first_visit = Client()
    first_visit.force_login(user)
    first_visit.post(ADD_URL, {"sku": variant.sku, "quantity": 2})

    second_visit = Client()
    second_visit.force_login(user)

    assert "2 items in the cart" in second_visit.get(CART_URL).content.decode()


def test_the_product_page_offers_the_button_for_the_selected_variant(client: Client) -> None:
    variant = a_variant()

    page = client.get(f"/en/product/{variant.product.slug}/").content.decode()

    assert f'name="sku" value="{variant.sku}"' in page
    assert 'action="/en/cart/add/"' in page


def test_the_product_page_disables_the_button_when_nothing_is_left(client: Client) -> None:
    sold_out = a_variant(on_hand=0)
    in_stock = a_variant(on_hand=3)

    sold_out_page = client.get(f"/en/product/{sold_out.product.slug}/").content.decode()
    in_stock_page = client.get(f"/en/product/{in_stock.product.slug}/").content.decode()

    # The attribute the server renders, not the x-bind that names the Alpine getter.
    assert "disabled>" in sold_out_page
    assert "disabled>" not in in_stock_page


def test_the_cart_page_reads_its_lines_in_a_fixed_number_of_queries(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    """A cart of many lines costs the same as a cart of one.

    Four lines, each with a photograph and a brand, and the page must not walk to the
    variant, the product, the brand or the stock row per line. The five are the session,
    the cart, the lines with everything joined onto them, the photographs prefetched in
    one go, and the header's category navigation. The count is pinned so that a template
    reaching through a relation shows up here rather than in a slow page nobody measured.
    """
    for _ in range(4):
        variant = a_variant()
        ProductImageFactory.create(product=variant.product)
        client.post(ADD_URL, {"sku": variant.sku, "quantity": 1})

    with django_assert_num_queries(5):
        client.get(CART_URL)


def test_updating_a_sku_that_is_not_in_the_catalogue_says_so(client: Client) -> None:
    response = client.post(UPDATE_URL, {"sku": "NOT-A-SKU", "quantity": 2}, headers=HTMX)

    assert "no longer in the catalogue" in response.content.decode()


def test_updating_without_a_cart_at_all_says_the_cart_is_empty(client: Client) -> None:
    variant = a_variant()

    response = client.post(UPDATE_URL, {"sku": variant.sku, "quantity": 2}, headers=HTMX)

    assert "Your cart is empty." in response.content.decode()
    assert not CartItem.objects.exists()


def test_raising_a_line_beyond_the_shelf_says_so_and_leaves_it_alone(client: Client) -> None:
    variant = a_variant(on_hand=3)
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 2})

    response = client.post(UPDATE_URL, {"sku": variant.sku, "quantity": 9}, headers=HTMX)

    assert "Only 3 of this item are left in stock." in response.content.decode()
    assert CartItem.objects.get().quantity == 2


def test_adding_a_variant_with_an_empty_shelf_says_it_is_out_of_stock(client: Client) -> None:
    variant = a_variant(on_hand=0)

    response = client.post(ADD_URL, {"sku": variant.sku, "quantity": 1}, headers=HTMX)

    assert "This item is out of stock." in response.content.decode()


def test_removing_a_sku_that_is_not_in_the_catalogue_says_so(client: Client) -> None:
    response = client.post(REMOVE_URL, {"sku": "NOT-A-SKU"}, headers=HTMX)

    assert "no longer in the catalogue" in response.content.decode()


def test_a_refusal_without_htmx_is_carried_by_the_messages_framework(client: Client) -> None:
    variant = a_variant(on_hand=1)

    response = client.post(ADD_URL, {"sku": variant.sku, "quantity": 4}, follow=True)

    assert response.redirect_chain == [(CART_URL, 302)]
    assert "Only 1 of this item is left in stock." in response.content.decode()
    assert not CartItem.objects.exists()
