"""The gap task 4.0 exists to close: checkout requires a signed-in customer
(orders.views.checkout, @login_required) and, until LOGIN_URL pointed anywhere,
an anonymous visitor hit a redirect to a page that did not exist.
"""

import pytest
from django.test import Client

from cart.tests.test_services import a_variant
from users.tests.factories import DEFAULT_PASSWORD, UserFactory

CHECKOUT_URL = "/en/checkout/"
LOGIN_URL = "/en/account/login/"
ADD_URL = "/en/cart/add/"

pytestmark = pytest.mark.django_db


def test_a_signed_in_customer_reaches_checkout_directly(client: Client) -> None:
    user = UserFactory.create()
    client.force_login(user)

    response = client.get(CHECKOUT_URL)

    assert response.status_code == 200


def test_an_anonymous_visitor_is_sent_to_login_and_back_to_checkout(client: Client) -> None:
    user = UserFactory.create()
    variant = a_variant()
    client.post(ADD_URL, {"sku": variant.sku, "quantity": 1})

    redirected = client.get(CHECKOUT_URL)
    assert redirected.status_code == 302
    assert redirected["Location"] == f"{LOGIN_URL}?next={CHECKOUT_URL}"

    logged_in = client.post(
        redirected["Location"],
        {"email": user.email, "password": DEFAULT_PASSWORD},
    )

    assert logged_in.status_code == 302
    assert logged_in["Location"] == CHECKOUT_URL
    landed = client.get(logged_in["Location"])
    assert landed.status_code == 200
