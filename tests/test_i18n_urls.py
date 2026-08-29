import pytest
from django.test import Client


@pytest.mark.django_db
@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_the_storefront_answers_under_every_language_prefix(client: Client, language: str) -> None:
    response = client.get(f"/{language}/")

    assert response.status_code == 200
    assert response.headers["Content-Language"] == language


def test_the_root_redirects_to_a_language_prefix(client: Client) -> None:
    """prefix_default_language=True: the root is not a page, it is a choice of language."""
    response = client.get("/")

    assert response.status_code == 302
    assert response.headers["Location"] == "/uk/"


@pytest.mark.django_db
def test_the_admin_and_the_api_stay_outside_the_language_prefix(client: Client) -> None:
    """The admin picks its own language and an API client asks for one in a header."""
    assert client.get("/admin/").status_code == 302
    assert client.get("/api/schema/").status_code == 200
    assert client.get("/uk/admin/").status_code == 404
    assert client.get("/uk/api/schema/").status_code == 404
