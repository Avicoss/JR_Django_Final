"""users:register -- account creation and the no-disclosure rule around it.

A collision (the address is already registered, in any case) must produce a response
indistinguishable from a fresh registration: same status code, same redirect target,
same page. Otherwise the form becomes a way to probe which addresses have an account.
"""

import re

import pytest
from django.core import mail
from django.test import Client

from users.models import User
from users.tests.factories import UserFactory

REGISTER_URL = "/en/account/register/"

pytestmark = pytest.mark.django_db

VALID_PASSWORD = {"password1": "sturgeon-lantern-73", "password2": "sturgeon-lantern-73"}

_CSRF_TOKEN = re.compile(rb'name="csrfmiddlewaretoken" value="[^"]+"')


def _without_csrf_token(content: bytes) -> bytes:
    # Django mints a fresh, per-request CSRF token regardless of which branch the view
    # took, so two otherwise identical pages differ by this token alone. Comparing
    # around it is what makes the comparison a test of the response and not of the RNG.
    return _CSRF_TOKEN.sub(b"", content)


def test_registering_a_free_address_creates_an_account(client: Client) -> None:
    response = client.post(REGISTER_URL, {"email": "new.angler@example.com", **VALID_PASSWORD})

    assert response.status_code == 302
    user = User.objects.get(email="new.angler@example.com")
    assert user.check_password("sturgeon-lantern-73")


def test_the_stored_email_is_lower_case_regardless_of_how_it_was_typed(client: Client) -> None:
    client.post(REGISTER_URL, {"email": "New.Angler@Example.COM", **VALID_PASSWORD})

    assert User.objects.filter(email="new.angler@example.com").exists()


def test_registering_an_address_already_used_in_another_case_creates_no_second_account(
    client: Client,
) -> None:
    UserFactory.create(email="angler@example.com")

    client.post(REGISTER_URL, {"email": "ANGLER@Example.com", **VALID_PASSWORD})

    assert User.objects.filter(email__iexact="angler@example.com").count() == 1


def test_the_response_does_not_reveal_whether_the_address_was_already_registered(
    client: Client,
) -> None:
    UserFactory.create(email="taken@example.com")

    response_for_taken = client.post(REGISTER_URL, {"email": "taken@example.com", **VALID_PASSWORD})
    response_for_free = client.post(
        REGISTER_URL, {"email": "still-free@example.com", **VALID_PASSWORD}
    )

    assert response_for_taken.status_code == response_for_free.status_code == 302
    assert response_for_taken["Location"] == response_for_free["Location"]
    followed_taken = client.get(response_for_taken["Location"])
    followed_free = client.get(response_for_free["Location"])
    assert _without_csrf_token(followed_taken.content) == _without_csrf_token(followed_free.content)


def test_a_collision_does_not_touch_the_existing_account(client: Client) -> None:
    existing = UserFactory.create(email="taken@example.com")
    original_password_hash = existing.password

    client.post(REGISTER_URL, {"email": "TAKEN@example.com", **VALID_PASSWORD})

    existing.refresh_from_db()
    assert existing.password == original_password_hash


def test_registration_does_not_ask_for_a_name_or_a_phone_number(client: Client) -> None:
    response = client.get(REGISTER_URL)

    field_names = set(response.context["form"].fields)
    assert field_names == {"email", "password1", "password2"}


def test_a_mismatched_confirmation_is_refused(client: Client) -> None:
    response = client.post(
        REGISTER_URL,
        {
            "email": "someone@example.com",
            "password1": "sturgeon-lantern-73",
            "password2": "not-the-same-1",
        },
    )

    assert response.status_code == 200
    assert not User.objects.filter(email="someone@example.com").exists()


def test_registration_sends_no_email(client: Client) -> None:
    """The address is not verified, so registering sends nothing and the account works."""
    client.post(REGISTER_URL, {"email": "new.angler@example.com", **VALID_PASSWORD})

    assert mail.outbox == []
