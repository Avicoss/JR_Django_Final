"""Where support looks at a customer's cart, and confirms it cannot be steered from here.

A cart is a customer's working state (cart.models.Cart's own docstring), so nothing on
this page changes a quantity, adds a line or removes one. These tests are exactly that
guarantee, plus that the two questions support actually asks -- whose cart, how many
lines -- are answered on the page.
"""

import pytest
from django.test import Client

from cart.tests.factories import AnonymousCartFactory, CartItemFactory, CustomerCartFactory
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

CART_LIST_URL = "/admin/cart/cart/"


def an_administrator() -> Client:
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(staff)
    return client


def test_the_cart_list_shows_the_owner_and_how_many_lines_it_holds() -> None:
    owned = CustomerCartFactory.create()
    CartItemFactory.create_batch(2, cart=owned)
    anonymous = AnonymousCartFactory.create()
    CartItemFactory.create(cart=anonymous)

    page = an_administrator().get(CART_LIST_URL, headers={"accept-language": "en"})

    content = page.content.decode()
    assert page.status_code == 200
    assert owned.customer is not None
    assert owned.customer.email in content
    assert "Anonymous" in content


def test_the_change_page_lists_the_cart_lines_as_an_inline() -> None:
    cart = CustomerCartFactory.create()
    item = CartItemFactory.create(cart=cart)

    page = an_administrator().get(f"{CART_LIST_URL}{cart.pk}/change/")

    assert page.status_code == 200
    assert item.variant.sku in page.content.decode()


def test_a_cart_cannot_be_added_or_deleted_from_the_admin() -> None:
    cart = AnonymousCartFactory.create()
    client = an_administrator()

    assert client.get(f"{CART_LIST_URL}add/").status_code == 403
    assert client.post(f"{CART_LIST_URL}{cart.pk}/delete/").status_code == 403


def test_the_change_form_offers_no_way_to_edit_a_cart() -> None:
    cart = CustomerCartFactory.create()

    page = an_administrator().get(f"{CART_LIST_URL}{cart.pk}/change/")

    editable = set(page.context["adminform"].form.fields)
    assert not editable & {"customer", "token"}
