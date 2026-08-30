"""/api/users/ -- the JWT half of the account: register, sign in, refresh, sign out.

Four properties are what this file is for, and each of them is a way the endpoints could
look fine and be wrong:

- an answer must not say whether an address has an account, on either endpoint;
- a failed sign-in through the API has to be counted against the account by django-axes,
  the same as one through the storefront's form;
- a refresh token that has been spent must not work a second time;
- a refresh token that has been given back must not work at all.

The last of those has a boundary that is written down here rather than assumed: signing
out revokes the refresh token, and an access token already issued keeps working until it
expires, because it is verified from its signature and never reaches the database.
test_signing_out_does_not_reach_an_access_token_already_issued is that boundary as a
test, so that the day it moves, something says so.
"""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import timedelta
from typing import Any

import pytest
from axes.models import AccessAttempt
from django.urls import path
from django.utils import timezone
from pytest_django.fixtures import Settings
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from config.urls import urlpatterns as storefront_urlpatterns
from users.models import User
from users.tests.factories import DEFAULT_PASSWORD, UserFactory

REGISTER_URL = "/api/users/register/"
LOGIN_URL = "/api/users/login/"
REFRESH_URL = "/api/users/refresh/"
LOGOUT_URL = "/api/users/logout/"
PROBE_URL = "/api/probe/"
WEB_LOGIN_URL = "/en/account/login/"

UNAUTHORIZED = 401
LOCKED_OUT = 429

pytestmark = [pytest.mark.django_db, pytest.mark.urls(__name__)]


@api_view(["GET"])
def signed_in_as(request: Request) -> Response:
    return Response({"email": request.user.get_username()})


# Task 5.1 builds no resource of its own -- the resources are 5.2 -- but "an access token
# opens a protected endpoint" needs something to open, and inventing a real one here would
# be building 5.2 badly and early. This view carries no permission or authentication class
# of its own, so what the tests below exercise is exactly the project's own
# REST_FRAMEWORK defaults over the smallest view there is.
urlpatterns = [path("api/probe/", signed_in_as), *storefront_urlpatterns]


@pytest.fixture
def api() -> APIClient:
    return APIClient()


@pytest.fixture
def axes_api(settings: Settings) -> APIClient:
    """Both the local and the test settings switch axes off; a lockout test needs it on."""
    settings.AXES_ENABLED = True
    return APIClient()


def _token_pair(api: APIClient, user: User) -> dict[str, Any]:
    response = api.post(LOGIN_URL, {"email": user.email, "password": DEFAULT_PASSWORD})
    assert response.status_code == 200
    return dict(response.data)


def test_the_correct_pair_returns_an_access_and_a_refresh_token(api: APIClient) -> None:
    user = UserFactory.create()

    response = api.post(LOGIN_URL, {"email": user.email, "password": DEFAULT_PASSWORD})

    assert response.status_code == 200
    assert set(response.data) == {"access", "refresh"}
    assert AccessToken(response.data["access"])["user_id"] == str(user.pk)


@pytest.mark.parametrize("case_transform", [str.upper, str.capitalize, str.title])
def test_the_address_is_matched_whatever_case_it_is_typed_in(
    api: APIClient, case_transform: Any
) -> None:
    user = UserFactory.create(email="angler@example.com")

    response = api.post(
        LOGIN_URL, {"email": case_transform(user.email), "password": DEFAULT_PASSWORD}
    )

    assert response.status_code == 200


def test_a_wrong_password_and_an_unknown_address_are_refused_identically(api: APIClient) -> None:
    existing = UserFactory.create()

    for_existing = api.post(LOGIN_URL, {"email": existing.email, "password": "not-it-at-all"})
    for_unknown = api.post(
        LOGIN_URL, {"email": "nobody-registered@example.com", "password": "not-it-at-all"}
    )

    assert for_existing.status_code == for_unknown.status_code == UNAUTHORIZED
    assert for_existing.data == for_unknown.data


def test_an_inactive_account_is_refused_the_same_way(api: APIClient) -> None:
    """A separate refusal for a deactivated account would be a way to ask whether an
    address is registered at all, which is the same leak by another route."""
    blocked = UserFactory.create(is_active=False)

    for_blocked = api.post(LOGIN_URL, {"email": blocked.email, "password": DEFAULT_PASSWORD})
    for_unknown = api.post(
        LOGIN_URL, {"email": "nobody-registered@example.com", "password": DEFAULT_PASSWORD}
    )

    assert for_blocked.status_code == for_unknown.status_code == UNAUTHORIZED
    assert for_blocked.data == for_unknown.data


def test_registration_creates_an_account(api: APIClient) -> None:
    response = api.post(
        REGISTER_URL, {"email": "new.angler@example.com", "password": "sturgeon-lantern-73"}
    )

    assert response.status_code == 201
    created = User.objects.get(email="new.angler@example.com")
    assert created.check_password("sturgeon-lantern-73")


def test_the_registered_address_is_stored_canonically(api: APIClient) -> None:
    api.post(REGISTER_URL, {"email": " New.Angler@Example.COM ", "password": "sturgeon-lantern-73"})

    assert User.objects.filter(email="new.angler@example.com").exists()


def test_an_account_registered_through_the_api_signs_in_on_the_storefront(api: APIClient) -> None:
    """One account, made one way. The endpoint calls users.services.register_user, the
    same service users.views.register calls, so there is no second set of rules to drift."""
    api.post(REGISTER_URL, {"email": "new.angler@example.com", "password": "sturgeon-lantern-73"})

    response = APIClient().post(
        WEB_LOGIN_URL,
        {"email": "new.angler@example.com", "password": "sturgeon-lantern-73"},
        follow=True,
    )

    assert response.wsgi_request.user.is_authenticated


def test_registering_a_taken_address_answers_exactly_as_a_free_one_does(api: APIClient) -> None:
    UserFactory.create(email="taken@example.com")

    for_taken = api.post(REGISTER_URL, {"email": "TAKEN@example.com", "password": "sturgeon-73"})
    for_free = api.post(
        REGISTER_URL, {"email": "still-free@example.com", "password": "sturgeon-73"}
    )

    assert for_taken.status_code == for_free.status_code == 201
    assert for_taken.content == for_free.content == b""


def test_a_collision_creates_no_second_account_and_leaves_the_first_alone(api: APIClient) -> None:
    existing = UserFactory.create(email="taken@example.com")
    password_hash_before = existing.password

    api.post(REGISTER_URL, {"email": "Taken@Example.com", "password": "sturgeon-lantern-73"})

    assert User.objects.filter(email__iexact="taken@example.com").count() == 1
    existing.refresh_from_db()
    assert existing.password == password_hash_before


@pytest.mark.parametrize("weak_password", ["short", "12345678901", "password"])
def test_a_password_the_storefront_would_refuse_is_refused_here_too(
    api: APIClient, weak_password: str
) -> None:
    """AUTH_PASSWORD_VALIDATORS, the same list users.forms.RegistrationForm runs: too
    short, all numeric, and one of the common ones."""
    response = api.post(
        REGISTER_URL, {"email": "new.angler@example.com", "password": weak_password}
    )

    assert response.status_code == 400
    assert "password" in response.data
    assert not User.objects.filter(email="new.angler@example.com").exists()


def test_a_password_that_looks_like_the_address_is_refused(api: APIClient) -> None:
    """UserAttributeSimilarityValidator only fires if it is given the user being created,
    which means the serializer has to build one before it validates."""
    response = api.post(
        REGISTER_URL, {"email": "sturgeonlantern@example.com", "password": "sturgeonlantern"}
    )

    assert response.status_code == 400
    assert "password" in response.data


def test_an_access_token_opens_a_protected_endpoint(api: APIClient) -> None:
    user = UserFactory.create()
    tokens = _token_pair(api, user)

    response = api.get(PROBE_URL, headers={"Authorization": f"Bearer {tokens['access']}"})

    assert response.status_code == 200
    assert response.data == {"email": user.email}


def test_no_token_opens_nothing(api: APIClient) -> None:
    response = api.get(PROBE_URL)

    assert response.status_code == UNAUTHORIZED


def test_a_token_whose_signature_was_altered_opens_nothing(api: APIClient) -> None:
    user = UserFactory.create()
    access = _token_pair(api, user)["access"]
    header, payload, signature = access.split(".")
    # Flip a bit in the decoded signature rather than swapping a character in the text.
    # A 32-byte signature spells out as 43 base64url characters, and the last of them
    # carries four significant bits, not six: four adjacent characters therefore decode
    # to the same bytes, so replacing one of them with another from its own group forges
    # nothing and the token verifies. That version of this test passed about nineteen
    # times in twenty and told the truth none of them.
    raw = urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
    tampered = urlsafe_b64encode(bytes([raw[0] ^ 0x01]) + raw[1:]).rstrip(b"=").decode()
    forged = f"{header}.{payload}.{tampered}"
    assert forged != access

    response = api.get(PROBE_URL, headers={"Authorization": f"Bearer {forged}"})

    assert response.status_code == UNAUTHORIZED


def test_an_expired_access_token_opens_nothing(api: APIClient) -> None:
    user = UserFactory.create()
    expired = AccessToken.for_user(user)
    expired.set_exp(from_time=timezone.now() - timedelta(days=1))

    response = api.get(PROBE_URL, headers={"Authorization": f"Bearer {expired}"})

    assert response.status_code == UNAUTHORIZED


def test_refreshing_returns_a_new_pair(api: APIClient) -> None:
    user = UserFactory.create()
    tokens = _token_pair(api, user)

    response = api.post(REFRESH_URL, {"refresh": tokens["refresh"]})

    assert response.status_code == 200
    assert set(response.data) == {"access", "refresh"}
    assert response.data["refresh"] != tokens["refresh"]
    probe = api.get(PROBE_URL, headers={"Authorization": f"Bearer {response.data['access']}"})
    assert probe.status_code == 200


def test_a_refresh_token_that_has_been_used_does_not_work_again(api: APIClient) -> None:
    """Rotation is what makes a captured refresh token worth one request instead of a
    week of them, and it is only rotation if the spent one is actually refused."""
    user = UserFactory.create()
    spent = _token_pair(api, user)["refresh"]
    assert api.post(REFRESH_URL, {"refresh": spent}).status_code == 200

    replayed = api.post(REFRESH_URL, {"refresh": spent})

    assert replayed.status_code == UNAUTHORIZED


def test_signing_out_revokes_the_refresh_token(api: APIClient) -> None:
    user = UserFactory.create()
    tokens = _token_pair(api, user)

    assert api.post(LOGOUT_URL, {"refresh": tokens["refresh"]}).status_code == 200

    assert api.post(REFRESH_URL, {"refresh": tokens["refresh"]}).status_code == UNAUTHORIZED


def test_signing_out_does_not_reach_an_access_token_already_issued(api: APIClient) -> None:
    """The revocation boundary, written down rather than assumed.

    An access token is checked against its signature and never looked up in the database,
    so signing out cannot call one back: it stays usable until SIMPLE_JWT's
    ACCESS_TOKEN_LIFETIME runs out, which is why that value is minutes. Refusing an access
    token at sign-out would mean a blacklist lookup on every authenticated request. If
    that trade is ever made, this test is what says so.
    """
    user = UserFactory.create()
    tokens = _token_pair(api, user)
    api.post(LOGOUT_URL, {"refresh": tokens["refresh"]})

    response = api.get(PROBE_URL, headers={"Authorization": f"Bearer {tokens['access']}"})

    assert response.status_code == 200


def test_a_refresh_token_cannot_be_used_as_an_access_token(api: APIClient) -> None:
    user = UserFactory.create()
    refresh = _token_pair(api, user)["refresh"]

    response = api.get(PROBE_URL, headers={"Authorization": f"Bearer {refresh}"})

    assert response.status_code == UNAUTHORIZED


def test_repeated_failures_through_the_api_lock_the_account_out(
    axes_api: APIClient, settings: Settings
) -> None:
    """django-axes has to see an API sign-in the way it sees the storefront's form.

    simplejwt authenticates through django.contrib.auth.authenticate, which is where axes
    counts, but it hands it DRF's request wrapper -- and axes writes its verdict onto the
    object it is given while AxesMiddleware reads it off the Django request. See
    users.api.views.LoginView.get_serializer_context. Without that, this test still gets a
    401 forever and never the 429 that says the lockout was recognised.
    """
    user = UserFactory.create()

    for _ in range(settings.AXES_FAILURE_LIMIT + 1):
        response = axes_api.post(LOGIN_URL, {"email": user.email, "password": "wrong"})

    assert response.status_code == LOCKED_OUT
    assert list(AccessAttempt.objects.values_list("username", flat=True)) == [user.email]


def test_the_lockout_refuses_the_correct_password_too(
    axes_api: APIClient, settings: Settings
) -> None:
    """A 429 that a valid pair walks straight past would be decoration."""
    user = UserFactory.create()
    for _ in range(settings.AXES_FAILURE_LIMIT):
        axes_api.post(LOGIN_URL, {"email": user.email, "password": "wrong"})

    response = axes_api.post(LOGIN_URL, {"email": user.email, "password": DEFAULT_PASSWORD})

    assert response.status_code == LOCKED_OUT


def test_api_attempts_in_different_cases_are_charged_to_one_account(
    axes_api: APIClient, settings: Settings
) -> None:
    """Otherwise the limit is walked around by alternating Angler@ and angler@ (ADR 0008)."""
    user = UserFactory.create(email="angler@example.com")
    spellings = [user.email.upper(), user.email.capitalize(), user.email]

    for spelling in spellings * settings.AXES_FAILURE_LIMIT:
        response = axes_api.post(LOGIN_URL, {"email": spelling, "password": "wrong"})

    assert response.status_code == LOCKED_OUT
    assert list(AccessAttempt.objects.values_list("username", flat=True)) == [user.email]


def test_a_locked_out_account_and_an_unknown_address_still_answer_the_same_way(
    axes_api: APIClient, settings: Settings
) -> None:
    """The lockout counts unknown addresses too, so it cannot become the oracle that the
    refusal message is not."""
    user = UserFactory.create()
    unknown = "nobody-registered@example.com"

    for _ in range(settings.AXES_FAILURE_LIMIT + 1):
        for_existing = axes_api.post(LOGIN_URL, {"email": user.email, "password": "wrong"})
        for_unknown = axes_api.post(LOGIN_URL, {"email": unknown, "password": "wrong"})

    assert for_existing.status_code == for_unknown.status_code == LOCKED_OUT
    assert for_existing.content == for_unknown.content


def test_refreshing_does_not_need_the_client_to_be_signed_in(api: APIClient) -> None:
    """The refresh token is the credential. Requiring an access token as well would mean a
    client whose access token has expired -- the only client that ever needs this endpoint
    -- could never use it."""
    user = UserFactory.create()
    refresh = str(RefreshToken.for_user(user))

    assert APIClient().post(REFRESH_URL, {"refresh": refresh}).status_code == 200
