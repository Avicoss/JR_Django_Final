"""The personal cabinet's landing page: who is signed in, and where the rest of it is."""

import pytest
from django.test import Client

from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

ACCOUNT_URL = "/en/account/"
LOGIN_URL = "/en/account/login/"


def test_an_anonymous_visitor_is_sent_to_login_and_back(client: Client) -> None:
    response = client.get(ACCOUNT_URL)

    assert response.status_code == 302
    assert response.headers["Location"] == f"{LOGIN_URL}?next={ACCOUNT_URL}"


def test_a_signed_in_customer_sees_their_own_email(client: Client) -> None:
    customer = UserFactory.create(email="angler@example.com")
    client.force_login(customer)

    body = client.get(ACCOUNT_URL).content.decode()

    assert "angler@example.com" in body


def test_the_page_links_to_order_history_and_password_change(client: Client) -> None:
    customer = UserFactory.create()
    client.force_login(customer)

    body = client.get(ACCOUNT_URL).content.decode()

    assert "/en/account/orders/" in body
    assert "/en/account/password/change/" in body


def test_the_header_links_a_signed_in_customer_to_their_account(client: Client) -> None:
    customer = UserFactory.create()
    client.force_login(customer)

    body = client.get("/en/").content.decode()

    assert '/en/account/"' in body


def test_the_header_offers_no_account_link_to_an_anonymous_visitor(client: Client) -> None:
    body = client.get("/en/").content.decode()

    assert '/en/account/"' not in body


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_the_account_page_answers_under_every_language_prefix(
    client: Client, language: str
) -> None:
    customer = UserFactory.create()
    client.force_login(customer)

    response = client.get(f"/{language}/account/")

    assert response.status_code == 200
    assert response.headers["Content-Language"] == language
