"""The anonymous-cart merge (cart.signals, ADR 0002) fires from django.contrib.auth's
user_logged_in signal. This is not a test of the merge itself -- cart/tests/test_merge.py
already covers the invariant -- it is a test that our login view still sends that
signal, through the real form, the way a customer actually reaches it.
"""

import pytest
from django.test import Client

from cart.models import Cart, CartItem
from cart.services import CART_TOKEN_SESSION_KEY
from cart.tests.test_services import a_variant
from users.tests.factories import DEFAULT_PASSWORD, UserFactory

ADD_URL = "/en/cart/add/"
LOGIN_URL = "/en/account/login/"

pytestmark = pytest.mark.django_db


def test_an_anonymous_cart_is_merged_into_the_account_on_login_through_the_form(
    client: Client,
) -> None:
    user = UserFactory.create()
    variant = a_variant()
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 2})
    assert client.session[CART_TOKEN_SESSION_KEY]

    client.post(LOGIN_URL, {"email": user.email, "password": DEFAULT_PASSWORD})

    account_cart = Cart.objects.get(customer=user)
    assert CartItem.objects.get(cart=account_cart, variant=variant).quantity == 2
    assert CART_TOKEN_SESSION_KEY not in client.session
