import pytest
from django.test import Client

from users.tests.factories import DEFAULT_PASSWORD, UserFactory

CHANGE_URL = "/en/account/password/change/"
LOGIN_URL = "/en/account/login/"

pytestmark = pytest.mark.django_db


def test_a_signed_in_customer_can_change_their_password(client: Client) -> None:
    user = UserFactory.create()
    client.force_login(user)

    response = client.post(
        CHANGE_URL,
        {
            "old_password": DEFAULT_PASSWORD,
            "new_password1": "a-completely-different-93",
            "new_password2": "a-completely-different-93",
        },
    )

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.check_password("a-completely-different-93")


def test_the_wrong_old_password_is_refused(client: Client) -> None:
    user = UserFactory.create()
    client.force_login(user)

    client.post(
        CHANGE_URL,
        {
            "old_password": "definitely-wrong",
            "new_password1": "a-completely-different-93",
            "new_password2": "a-completely-different-93",
        },
    )

    user.refresh_from_db()
    assert user.check_password(DEFAULT_PASSWORD)


def test_an_anonymous_visitor_is_sent_to_the_login_page(client: Client) -> None:
    response = client.get(CHANGE_URL)

    assert response.status_code == 302
    assert response["Location"].startswith(LOGIN_URL)
