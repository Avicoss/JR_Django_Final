import pytest
from axes.models import AccessAttempt
from django.test import Client
from pytest_django.fixtures import Settings

from users.tests.factories import UserFactory

LOGIN_URL = "/admin/login/"
LOCKED_OUT = 429


@pytest.fixture
def axes_client(settings: Settings) -> Client:
    """Both the local and the test settings switch axes off; a lockout test needs it on."""
    settings.AXES_ENABLED = True
    return Client()


@pytest.mark.django_db
def test_a_failed_login_is_recorded_against_the_email(
    axes_client: Client, settings: Settings
) -> None:
    user = UserFactory.create()

    for _ in range(settings.AXES_FAILURE_LIMIT + 1):
        response = axes_client.post(LOGIN_URL, {"username": user.email, "password": "wrong"})

    assert response.status_code == LOCKED_OUT
    assert list(AccessAttempt.objects.values_list("username", flat=True)) == [user.email]


@pytest.mark.django_db
def test_attempts_in_different_cases_are_charged_to_one_account(
    axes_client: Client, settings: Settings
) -> None:
    user = UserFactory.create()
    spellings = [user.email.upper(), user.email.capitalize(), user.email]
    attempts = spellings * settings.AXES_FAILURE_LIMIT

    for spelling in attempts:
        response = axes_client.post(LOGIN_URL, {"username": spelling, "password": "wrong"})

    assert response.status_code == LOCKED_OUT
    assert list(AccessAttempt.objects.values_list("username", flat=True)) == [user.email]
