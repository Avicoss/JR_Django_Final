"""The limits on the doors that create accounts and hand out credentials, and the one
shape every 429 leaves through.

django-axes already counted failed sign-ins before this, and still does: what it cannot
see is a flood. Registration never reaches authenticate() at all, so a bot creating
accounts is counted by nothing; and a caller trying one password against a thousand
different addresses leaves a thousand first failures and no lockout. Password reset is
mail this shop sends on a stranger's instruction. Those three are what is counted here.

Two properties are worth more than the numbers and each has a test of its own:

- the allowance is counted against the caller's address, and a caller who writes their
  own X-Forwarded-For does not get a fresh one -- otherwise every limit here passes its
  test, publishes its 429 in the schema, and is walked around in production by one
  header;
- signing in and registering each have one allowance across both doors, so neither can
  be spent on the API and then spent again on the web form.

The rates below are smaller than the configured ones only to keep the run short. What is
under test is that the number a deployment configures is the number enforced.
"""

from collections.abc import Iterator

import pytest
from django.core.cache import cache
from django.test import Client
from pytest_django.fixtures import Settings
from rest_framework.test import APIClient

from core.models import OutboxMessage
from users.models import User
from users.tests.factories import DEFAULT_PASSWORD, UserFactory

API_LOGIN_URL = "/api/users/login/"
API_REGISTER_URL = "/api/users/register/"
WEB_LOGIN_URL = "/en/account/login/"
WEB_REGISTER_URL = "/en/account/register/"
WEB_PASSWORD_RESET_URL = "/en/account/password/reset/"

TOO_MANY_REQUESTS = 429
CREATED = 201
OK = 200

LOGIN_RATE = "3/min"
REGISTRATION_RATE = "4/hour"
PASSWORD_RESET_RATE = "2/hour"

PASSWORD = "sturgeon-lantern-73"
WEB_PASSWORD = {"password1": PASSWORD, "password2": PASSWORD}

pytestmark = pytest.mark.django_db


def _allowance(rate: str) -> int:
    return int(rate.split("/")[0])


@pytest.fixture
def throttled(settings: Settings) -> Iterator[None]:
    """The test settings leave every scope without a rate, the way they switch axes off.

    The cache is cleared at both ends. LocMemCache is process-wide and lives for the
    whole session, so a bucket left full here would refuse a request in an unrelated
    test, and one left full by an earlier test would refuse the first request in this one
    -- a failure that only appears once the suite is reordered.
    """
    cache.clear()
    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "DEFAULT_THROTTLE_RATES": {
            "login": LOGIN_RATE,
            "registration": REGISTRATION_RATE,
            "password-reset": PASSWORD_RESET_RATE,
        },
    }
    yield
    cache.clear()


@pytest.fixture
def locked_out(settings: Settings) -> Settings:
    """Both the local and the test settings switch axes off; a lockout test needs it on."""
    settings.AXES_ENABLED = True
    return settings


def test_the_api_sign_in_refuses_once_the_allowance_is_spent(throttled: None) -> None:
    """Counted whether the password was right or wrong, which is the whole difference
    from the lockout: axes never sees a correct sign-in, and a caller cycling through
    addresses never gives it a wrong one twice.
    """
    customer = UserFactory.create()
    credentials = {"email": customer.email, "password": DEFAULT_PASSWORD}
    api = APIClient()

    for _ in range(_allowance(LOGIN_RATE)):
        assert api.post(API_LOGIN_URL, credentials).status_code == OK

    response = api.post(API_LOGIN_URL, credentials)

    assert response.status_code == TOO_MANY_REQUESTS


def test_a_forged_forwarded_header_does_not_buy_a_fresh_allowance(throttled: None) -> None:
    """The reason this task is not a configuration change.

    X-Forwarded-For is an ordinary request header, and DRF's default -- NUM_PROXIES
    unset -- makes the whole of it the caller's identity. A bot that varies it then gets
    a brand new bucket per request while every test that does not send one still passes.
    """
    customer = UserFactory.create()
    credentials = {"email": customer.email, "password": DEFAULT_PASSWORD}
    api = APIClient()

    for attempt in range(_allowance(LOGIN_RATE)):
        api.post(API_LOGIN_URL, credentials, headers={"x-forwarded-for": f"203.0.113.{attempt}"})

    response = api.post(API_LOGIN_URL, credentials, headers={"x-forwarded-for": "198.51.100.77"})

    assert response.status_code == TOO_MANY_REQUESTS


def test_an_allowance_spent_signing_in_through_the_api_refuses_the_web_form(
    throttled: None, client: Client
) -> None:
    customer = UserFactory.create()
    credentials = {"email": customer.email, "password": DEFAULT_PASSWORD}
    api = APIClient()
    for _ in range(_allowance(LOGIN_RATE)):
        assert api.post(API_LOGIN_URL, credentials).status_code == OK

    response = client.post(WEB_LOGIN_URL, credentials)

    assert response.status_code == TOO_MANY_REQUESTS
    assert "_auth_user_id" not in client.session


def test_an_allowance_spent_on_the_web_sign_in_refuses_the_api(
    throttled: None, client: Client
) -> None:
    """The other direction. An API-only limit would be decorative while the same
    credentials open the same accounts through the form, and a form-only one would be
    decorative in exactly the same way.
    """
    customer = UserFactory.create()
    credentials = {"email": customer.email, "password": DEFAULT_PASSWORD}
    for _ in range(_allowance(LOGIN_RATE)):
        assert client.post(WEB_LOGIN_URL, credentials).status_code == 302

    response = APIClient().post(API_LOGIN_URL, credentials)

    assert response.status_code == TOO_MANY_REQUESTS


def test_an_allowance_spent_registering_through_the_api_refuses_the_web_form(
    throttled: None, client: Client
) -> None:
    api = APIClient()
    for attempt in range(_allowance(REGISTRATION_RATE)):
        created = api.post(
            API_REGISTER_URL, {"email": f"angler{attempt}@example.com", "password": PASSWORD}
        )
        assert created.status_code == CREATED

    response = client.post(
        WEB_REGISTER_URL, {"email": "through.the.form@example.com", **WEB_PASSWORD}
    )

    assert response.status_code == TOO_MANY_REQUESTS
    assert not User.objects.filter(email="through.the.form@example.com").exists()


def test_an_allowance_spent_on_the_web_form_refuses_the_api(
    throttled: None, client: Client
) -> None:
    """The other direction, and not a mirror of the test above for its own sake: an
    API-only limit would be decorative while the same account-creation path stands open
    on the form, and a form-only one would be decorative in exactly the same way.
    """
    for attempt in range(_allowance(REGISTRATION_RATE)):
        created = client.post(
            WEB_REGISTER_URL, {"email": f"angler{attempt}@example.com", **WEB_PASSWORD}
        )
        assert created.status_code == 302

    response = APIClient().post(
        API_REGISTER_URL, {"email": "through.the.api@example.com", "password": PASSWORD}
    )

    assert response.status_code == TOO_MANY_REQUESTS
    assert not User.objects.filter(email="through.the.api@example.com").exists()


def test_password_reset_stops_queueing_mail_once_the_allowance_is_spent(
    throttled: None, client: Client
) -> None:
    """Every accepted request here is mail sent to an address the caller chose."""
    customer = UserFactory.create()
    for _ in range(_allowance(PASSWORD_RESET_RATE)):
        client.post(WEB_PASSWORD_RESET_URL, {"email": customer.email})

    response = client.post(WEB_PASSWORD_RESET_URL, {"email": customer.email})

    assert response.status_code == TOO_MANY_REQUESTS
    assert OutboxMessage.objects.count() == _allowance(PASSWORD_RESET_RATE)


def test_the_storefront_refusal_is_a_page_a_customer_can_read(
    throttled: None, client: Client
) -> None:
    for _ in range(_allowance(PASSWORD_RESET_RATE) + 1):
        response = client.post(WEB_PASSWORD_RESET_URL, {"email": "angler@example.com"})

    assert response.status_code == TOO_MANY_REQUESTS
    assert response["Content-Type"].startswith("text/html")
    assert "Too many attempts" in response.content.decode()


def test_the_api_refusal_carries_the_code_every_other_refusal_carries(throttled: None) -> None:
    """core.api.serializers.ErrorResponseSerializer is what the schema promises for this
    status, and DRF's own handler answers a throttle with a `detail` and nothing else.
    """
    customer = UserFactory.create()
    credentials = {"email": customer.email, "password": DEFAULT_PASSWORD}
    api = APIClient()
    for _ in range(_allowance(LOGIN_RATE) + 1):
        response = api.post(API_LOGIN_URL, credentials)

    payload = response.json()

    assert response.status_code == TOO_MANY_REQUESTS
    assert set(payload) == {"code", "detail"}
    assert payload["code"] == "throttled"
    assert response["Retry-After"]


def test_an_api_lockout_carries_the_same_shape_as_a_throttled_request(
    locked_out: Settings,
) -> None:
    """The other 429 this project can answer with. Axes' own reply is text/plain, which
    an API client can neither parse nor switch on.
    """
    customer = UserFactory.create()
    api = APIClient()
    for _ in range(locked_out.AXES_FAILURE_LIMIT + 1):
        response = api.post(API_LOGIN_URL, {"email": customer.email, "password": "wrong"})

    assert response.status_code == TOO_MANY_REQUESTS
    assert response.json()["code"] == "locked_out"
    assert response.json()["detail"]


def test_a_storefront_lockout_is_a_page_rather_than_a_line_of_plain_text(
    locked_out: Settings,
) -> None:
    customer = UserFactory.create()
    web = Client()
    for _ in range(locked_out.AXES_FAILURE_LIMIT + 1):
        response = web.post(WEB_LOGIN_URL, {"email": customer.email, "password": "wrong"})

    assert response.status_code == TOO_MANY_REQUESTS
    assert response["Content-Type"].startswith("text/html")
    assert "Too many attempts" in response.content.decode()
