"""The abandoned-cart email's opt-out link (task 9.3), followed without signing in.

Built and verified the way users.services.request_password_reset builds and verifies a
password reset link -- a uidb64 and a token from a PasswordResetTokenGenerator subclass
of its own -- except there is no request behind it, since the message that carries this
link is written by a Celery worker, not rendered from a view.
"""

import pytest
from django.test import Client
from django.utils import translation
from django.utils.http import urlsafe_base64_encode

from users.models import User
from users.services import (
    build_abandoned_cart_opt_out_url,
    get_user_from_abandoned_cart_opt_out_link,
    opt_out_of_abandoned_cart_emails,
)
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def _opt_out_url(user: User) -> str:
    # build_abandoned_cart_opt_out_url's own docstring makes the caller responsible for
    # having the right language active; cart.tasks.send_abandoned_cart_email always
    # calls it from inside translation.override, and this stands in for that here so the
    # test does not depend on whatever language happened to be left active by whichever
    # test ran before it in the same process.
    with translation.override("uk"):
        return build_abandoned_cart_opt_out_url(user)


def _link_path(url: str) -> str:
    # build_abandoned_cart_opt_out_url returns an absolute URL (settings.SHOP_BASE_URL
    # plus the path); the test client wants the path alone.
    return url.removeprefix("http://localhost:8000")


def test_build_and_verify_round_trips_to_the_same_user() -> None:
    user = UserFactory.create()

    url = _opt_out_url(user)
    uidb64, token = url.rstrip("/").split("/")[-2:]

    assert get_user_from_abandoned_cart_opt_out_link(uidb64, token) == user


def test_a_tampered_token_does_not_verify() -> None:
    user = UserFactory.create()
    url = _opt_out_url(user)
    uidb64, token = url.rstrip("/").split("/")[-2:]

    assert get_user_from_abandoned_cart_opt_out_link(uidb64, "not-" + token) is None


def test_a_uid_naming_no_account_does_not_verify() -> None:
    bogus_uid = urlsafe_base64_encode(b"999999")

    assert get_user_from_abandoned_cart_opt_out_link(bogus_uid, "whatever-token") is None


def test_a_malformed_uid_does_not_verify() -> None:
    assert get_user_from_abandoned_cart_opt_out_link("not-base64!!", "whatever-token") is None


def test_a_link_stops_verifying_once_the_account_has_already_opted_out() -> None:
    """The single-use property, the same way a password reset link dies once the
    password it was for has actually changed: the value that produced the token is part
    of the hash, so using it once changes the very thing the token was checked against.
    """
    user = UserFactory.create()
    url = _opt_out_url(user)
    uidb64, token = url.rstrip("/").split("/")[-2:]

    opt_out_of_abandoned_cart_emails(user)

    assert get_user_from_abandoned_cart_opt_out_link(uidb64, token) is None


def test_opting_out_sets_the_marker() -> None:
    user = UserFactory.create()

    opt_out_of_abandoned_cart_emails(user)

    user.refresh_from_db()
    assert user.abandoned_cart_opt_out_at is not None


def test_opting_out_twice_leaves_the_first_timestamp_standing() -> None:
    user = UserFactory.create()
    opt_out_of_abandoned_cart_emails(user)
    user.refresh_from_db()
    first_timestamp = user.abandoned_cart_opt_out_at

    opt_out_of_abandoned_cart_emails(user)

    user.refresh_from_db()
    assert user.abandoned_cart_opt_out_at == first_timestamp


# -- the view ---------------------------------------------------------------------------


def test_get_with_a_valid_link_shows_the_confirm_form_without_opting_out(client: Client) -> None:
    user = UserFactory.create()
    url = _opt_out_url(user)

    response = client.get(_link_path(url))

    assert response.status_code == 200
    assert b"<form" in response.content
    user.refresh_from_db()
    assert user.abandoned_cart_opt_out_at is None


def test_post_with_a_valid_link_opts_out_and_redirects(client: Client) -> None:
    user = UserFactory.create()
    url = _opt_out_url(user)

    response = client.post(_link_path(url))

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.abandoned_cart_opt_out_at is not None


def _tampered_path(url: str) -> str:
    # One character changed inside the token's own path segment, not appended after
    # the trailing slash -- appending there would build an address the urlconf itself
    # does not match, which tests the resolver rather than this view.
    path = _link_path(url)
    assert path.endswith("/")
    last_token_char = path[-2]
    replacement = "0" if last_token_char != "0" else "1"
    return f"{path[:-2]}{replacement}/"


def test_get_with_an_invalid_link_says_so_and_opts_out_nobody(client: Client) -> None:
    user = UserFactory.create()
    url = _opt_out_url(user)

    response = client.get(_tampered_path(url))

    assert response.status_code == 200
    # Pinned in the language the link's own /uk/ prefix renders in (CONVENTIONS
    # section 10): an unpinned "no longer works" would pass only while the catalogue
    # was empty and start failing the day this string was translated.
    assert "Це посилання більше не працює".encode() in response.content
    user.refresh_from_db()
    assert user.abandoned_cart_opt_out_at is None


def test_post_with_an_invalid_link_opts_out_nobody(client: Client) -> None:
    user = UserFactory.create()
    url = _opt_out_url(user)

    client.post(_tampered_path(url))

    user.refresh_from_db()
    assert user.abandoned_cart_opt_out_at is None
