"""core.ratelimit -- who a limit is counted against, and where the count is kept.

Both are the whole of it. An identity a caller can choose makes every rate below
decoration, and a count held in the process is one count per worker: the same limit
enforced four times over on a four-pod deployment, which is no limit at all (ADR 0007).
"""

from collections.abc import Iterator

import pytest
from django.core.cache import cache
from django.http import HttpRequest
from django.test import RequestFactory
from pytest_django.fixtures import Settings

from core.ratelimit import RegistrationRateThrottle, client_ip, is_rate_limited

# The address the connection actually arrived from, and a chain the caller sent along
# with it. The chain uses ranges reserved for documentation (RFC 5737) so that nothing
# here can be mistaken for a real address.
PEER = "10.0.0.7"
FORWARDED_CHAIN = "203.0.113.9, 198.51.100.4"

REGISTRATION_RATE = "2/min"


def _request(rf: RequestFactory, forwarded_for: str | None = None) -> HttpRequest:
    headers = {"x-forwarded-for": forwarded_for} if forwarded_for else {}
    return rf.post("/en/account/register/", REMOTE_ADDR=PEER, headers=headers)


@pytest.fixture
def registration_rate(settings: Settings) -> Iterator[None]:
    """The test settings leave every scope without a rate; this one needs one.

    LocMemCache is process-wide and lives for the whole session, so the bucket is cleared
    at both ends: one left full here would refuse a request in an unrelated test, and one
    left full by an earlier test would refuse the first request in this one.
    """
    cache.clear()
    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "DEFAULT_THROTTLE_RATES": {"registration": REGISTRATION_RATE},
    }
    yield
    cache.clear()


def test_with_no_proxy_in_front_the_forwarded_header_is_ignored(rf: RequestFactory) -> None:
    """TRUSTED_PROXY_COUNT is 0 here, as it is in compose and in the test settings.

    DRF's own default is to trust the whole chain when the setting says nothing, which
    hands the caller a fresh identity for every request they care to invent.
    """
    assert client_ip(_request(rf, forwarded_for=FORWARDED_CHAIN)) == PEER


def test_behind_one_proxy_the_address_is_the_last_entry_of_the_forwarded_chain(
    rf: RequestFactory, settings: Settings
) -> None:
    """The one proxy appends the address it accepted the connection from, so the tail of
    the chain is the only entry it wrote and the only one worth believing. Everything
    ahead of it came from the caller.
    """
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "NUM_PROXIES": 1}

    assert client_ip(_request(rf, forwarded_for=FORWARDED_CHAIN)) == "198.51.100.4"


def test_the_count_is_kept_in_the_cache_and_not_on_the_throttle(
    rf: RequestFactory, registration_rate: None
) -> None:
    """Every call below builds its own throttle, so the only thing carrying the count
    from one to the next is the cache -- Redis in production, shared by every pod.
    Clearing it is enough to give the allowance back, which nothing on an instance could
    explain.
    """
    request = _request(rf)

    assert not is_rate_limited(request, RegistrationRateThrottle)
    assert not is_rate_limited(request, RegistrationRateThrottle)
    assert is_rate_limited(request, RegistrationRateThrottle)
    assert cache.get(f"throttle_registration_{PEER}")

    cache.clear()

    assert not is_rate_limited(request, RegistrationRateThrottle)
