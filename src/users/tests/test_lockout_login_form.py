"""django-axes, through this project's own login form and not /admin/login/.

test_lockout.py already proves AXES_USERNAME_CALLABLE folds case at the admin's own
login. This proves the same thing at the address a customer actually uses, where the
field is named `email` rather than `username` -- users.auth.username_from_credentials
has to recognise that key too, or the account limb of the lockout falls back to IP only.
"""

import pytest
from axes.models import AccessAttempt
from django.test import Client
from pytest_django.fixtures import Settings

from users.tests.factories import DEFAULT_PASSWORD, UserFactory

LOGIN_URL = "/en/account/login/"
LOCKED_OUT = 429


@pytest.fixture
def axes_client(settings: Settings) -> Client:
    settings.AXES_ENABLED = True
    return Client()


@pytest.mark.django_db
def test_repeated_failures_through_the_storefront_form_lock_the_account(
    axes_client: Client, settings: Settings
) -> None:
    user = UserFactory.create()

    for _ in range(settings.AXES_FAILURE_LIMIT + 1):
        response = axes_client.post(LOGIN_URL, {"email": user.email, "password": "wrong"})

    assert response.status_code == LOCKED_OUT
    assert list(AccessAttempt.objects.values_list("username", flat=True)) == [user.email]


@pytest.mark.django_db
def test_the_correct_password_is_refused_once_the_account_is_locked(
    axes_client: Client, settings: Settings
) -> None:
    user = UserFactory.create()
    for _ in range(settings.AXES_FAILURE_LIMIT):
        axes_client.post(LOGIN_URL, {"email": user.email, "password": "wrong"})

    response = axes_client.post(LOGIN_URL, {"email": user.email, "password": DEFAULT_PASSWORD})

    assert response.status_code == LOCKED_OUT
