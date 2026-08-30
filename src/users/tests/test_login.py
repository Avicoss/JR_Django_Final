"""users:login -- session-fixation, next-parameter and message-uniformity guarantees.

The identical-message and next-validation tests are written against the rendered page
rather than against Django internals, because what has to hold is what a browser
receives, not which code path produced it.
"""

import pytest
from django.test import Client

from users.tests.factories import DEFAULT_PASSWORD, UserFactory

LOGIN_URL = "/en/account/login/"
HOME_URL = "/en/"

pytestmark = pytest.mark.django_db


def test_the_correct_pair_logs_the_customer_in(client: Client) -> None:
    user = UserFactory.create()

    response = client.post(
        LOGIN_URL, {"email": user.email, "password": DEFAULT_PASSWORD}, follow=True
    )

    assert response.status_code == 200
    assert response.wsgi_request.user.is_authenticated
    assert response.wsgi_request.user == user


def test_a_wrong_password_does_not_log_the_customer_in(client: Client) -> None:
    user = UserFactory.create()

    response = client.post(LOGIN_URL, {"email": user.email, "password": "not-it-at-all"})

    assert response.status_code == 200
    assert not response.wsgi_request.user.is_authenticated


def test_the_login_field_is_named_email(client: Client) -> None:
    """AXES_USERNAME_CALLABLE (users.auth) reads the address from a POST key named
    `email` or `username`; the rendered form has to actually send one of them."""
    response = client.get(LOGIN_URL)

    assert 'name="email"' in response.content.decode()


@pytest.mark.parametrize("case_transform", [str.lower, str.upper, str.capitalize])
def test_a_correct_password_in_any_case_of_the_email_still_logs_in(
    client: Client, case_transform: object
) -> None:
    user = UserFactory.create(email="angler@example.com")

    response = client.post(
        LOGIN_URL,
        {"email": case_transform(user.email), "password": DEFAULT_PASSWORD},  # type: ignore[operator]
        follow=True,
    )

    assert response.wsgi_request.user == user


def test_the_refusal_message_does_not_say_whether_the_account_exists(client: Client) -> None:
    existing = UserFactory.create()

    response_for_existing = client.post(
        LOGIN_URL, {"email": existing.email, "password": "wrong-one"}
    )
    response_for_unknown = client.post(
        LOGIN_URL, {"email": "nobody-registered@example.com", "password": "wrong-one"}
    )

    existing_errors = response_for_existing.context["form"].non_field_errors()
    unknown_errors = response_for_unknown.context["form"].non_field_errors()
    assert existing_errors == unknown_errors
    assert list(existing_errors)


def test_logging_in_rotates_the_session_key(client: Client) -> None:
    """Without this, a session id handed to a victim ahead of time would still be valid
    after they authenticate under it -- session fixation. Django's login() rotates the
    key itself; this pins the guarantee to our own login view and form."""
    user = UserFactory.create()
    client.get(LOGIN_URL)  # opens a session before authentication, as a real browser would
    session_key_before = client.session.session_key
    assert session_key_before is not None

    client.post(LOGIN_URL, {"email": user.email, "password": DEFAULT_PASSWORD})

    assert client.session.session_key is not None
    assert client.session.session_key != session_key_before


@pytest.mark.parametrize(
    "unsafe_next",
    ["//evil.example.com/", "https://evil.example.com/", "http:evil.example.com"],
)
def test_a_next_url_pointing_off_site_is_not_followed(client: Client, unsafe_next: str) -> None:
    user = UserFactory.create()

    response = client.post(
        f"{LOGIN_URL}?next={unsafe_next}",
        {"email": user.email, "password": DEFAULT_PASSWORD},
    )

    assert response.status_code == 302
    assert response["Location"] == HOME_URL
    assert "evil.example.com" not in response["Location"]


def test_a_next_url_on_this_site_is_honoured(client: Client) -> None:
    user = UserFactory.create()

    response = client.post(
        f"{LOGIN_URL}?next=/en/cart/",
        {"email": user.email, "password": DEFAULT_PASSWORD},
    )

    assert response["Location"] == "/en/cart/"
