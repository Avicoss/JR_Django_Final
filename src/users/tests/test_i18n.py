import pytest
from django.test import Client

from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_login_page_opens_in_every_storefront_language(client: Client, language: str) -> None:
    response = client.get(f"/{language}/account/login/")

    assert response.status_code == 200


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_register_page_opens_in_every_storefront_language(client: Client, language: str) -> None:
    response = client.get(f"/{language}/account/register/")

    assert response.status_code == 200


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_password_change_page_opens_in_every_storefront_language(
    client: Client, language: str
) -> None:
    client.force_login(UserFactory.create())

    response = client.get(f"/{language}/account/password/change/")

    assert response.status_code == 200


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_password_reset_page_opens_in_every_storefront_language(
    client: Client, language: str
) -> None:
    response = client.get(f"/{language}/account/password/reset/")

    assert response.status_code == 200
