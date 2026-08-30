"""users:profile -- a customer's own name and phone, and the email that never moves."""

import pytest
from django.test import Client

from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PROFILE_URL = "/en/account/profile/"
LOGIN_URL = "/en/account/login/"


def test_a_signed_in_customer_can_update_their_name_and_phone(client: Client) -> None:
    customer = UserFactory.create(first_name="Taras", last_name="Bondarenko", phone="+380501234567")
    client.force_login(customer)

    response = client.post(
        PROFILE_URL,
        {"first_name": "Ostap", "last_name": "Kovalenko", "phone": "+380671112233"},
    )

    assert response.status_code == 302
    customer.refresh_from_db()
    assert customer.first_name == "Ostap"
    assert customer.last_name == "Kovalenko"
    assert customer.phone == "+380671112233"


def test_a_phone_too_long_for_the_column_leaves_the_stored_profile_untouched(
    client: Client,
) -> None:
    customer = UserFactory.create(first_name="Taras", phone="+380501234567")
    client.force_login(customer)

    response = client.post(
        PROFILE_URL,
        {"first_name": "Ostap", "last_name": "Kovalenko", "phone": "+380" + "1" * 40},
    )

    assert response.status_code == 200
    customer.refresh_from_db()
    assert customer.first_name == "Taras"
    assert customer.phone == "+380501234567"


def test_an_email_typed_into_the_post_body_changes_nothing(client: Client) -> None:
    """The whole point of ADR 0008: the login and the order mail address is fixed here.

    ProfileForm.Meta.fields names only first_name, last_name and phone, so an "email"
    key in the body is never read -- there is no field for a ModelForm to bind it to,
    with or without a script trying.
    """
    customer = UserFactory.create(email="angler@example.com")
    client.force_login(customer)

    response = client.post(
        PROFILE_URL,
        {
            "first_name": "Taras",
            "last_name": "Bondarenko",
            "phone": "+380501234567",
            "email": "somebody-else@example.com",
        },
    )

    assert response.status_code == 302
    customer.refresh_from_db()
    assert customer.email == "angler@example.com"
    assert not User.objects.filter(email="somebody-else@example.com").exists()


def test_the_profile_page_shows_the_email_as_read_only_text(client: Client) -> None:
    customer = UserFactory.create(email="angler@example.com")
    client.force_login(customer)

    page = client.get(PROFILE_URL).content.decode()

    assert "angler@example.com" in page
    # There is no input a browser could post an edited address through -- the only
    # place "email" can appear in the markup is the read-only text itself.
    assert 'name="email"' not in page


def test_the_form_arrives_filled_in_with_the_current_values(client: Client) -> None:
    customer = UserFactory.create(first_name="Taras", last_name="Bondarenko", phone="+380501234567")
    client.force_login(customer)

    page = client.get(PROFILE_URL).content.decode()

    assert 'value="Taras"' in page
    assert 'value="Bondarenko"' in page
    assert 'value="+380501234567"' in page


def test_an_anonymous_visitor_is_sent_to_the_login_page(client: Client) -> None:
    response = client.get(PROFILE_URL)

    assert response.status_code == 302
    assert response.headers["Location"] == f"{LOGIN_URL}?next={PROFILE_URL}"


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_the_profile_page_answers_under_every_language_prefix(
    client: Client, language: str
) -> None:
    customer = UserFactory.create()
    client.force_login(customer)

    response = client.get(f"/{language}/account/profile/")

    assert response.status_code == 200
    assert response.headers["Content-Language"] == language
