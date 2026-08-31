import pytest
from django.core.cache import cache
from django.test import Client
from pytest_django.fixtures import DjangoAssertNumQueries, Settings

from catalog.tests.factories import ProductFactory
from catalog.views import SEARCH_SUGGESTIONS_LIMIT

pytestmark = pytest.mark.django_db

SUGGESTIONS = "/en/search/suggestions/"
TOO_MANY_REQUESTS = 429

# Smaller than the configured rate only to keep the test short; what is under test is
# that the number a deployment configures is the number enforced.
SUGGESTIONS_RATE = "5/min"


def test_a_matching_term_lists_the_product(client: Client) -> None:
    product = ProductFactory.create(name_en="Shimano Stradic reel")

    body = client.get(SUGGESTIONS, {"q": "stradic"}).content.decode()

    assert product.name in body


def test_an_inactive_product_is_not_suggested(client: Client) -> None:
    ProductFactory.create(name_en="Shimano Stradic reel", is_active=False)

    body = client.get(SUGGESTIONS, {"q": "stradic"}).content.decode()

    assert "Shimano Stradic reel" not in body


def test_a_blank_term_answers_with_nothing(client: Client) -> None:
    ProductFactory.create_batch(3, name_en="Shimano Stradic reel")

    response = client.get(SUGGESTIONS)

    assert response.status_code == 200
    assert response.content.decode().strip() == ""


def test_the_result_is_capped(client: Client) -> None:
    for i in range(SEARCH_SUGGESTIONS_LIMIT + 5):
        ProductFactory.create(name_en=f"Shimano Stradic reel {i}")

    body = client.get(SUGGESTIONS, {"q": "stradic"}).content.decode()

    assert body.count("site-search__suggestion") <= SEARCH_SUGGESTIONS_LIMIT


def test_an_unusual_query_does_not_break_the_endpoint(client: Client) -> None:
    for term in ("   ", "a" * 5000, "%%%'; DROP TABLE catalog_product; --", "😀🎣" * 50):
        assert client.get(SUGGESTIONS, {"q": term}).status_code == 200


def test_the_query_count_does_not_grow_with_the_number_of_matches(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    for i in range(3):
        ProductFactory.create(name_en=f"Shimano Stradic reel {i}")
    with django_assert_num_queries(2):
        client.get(SUGGESTIONS, {"q": "stradic"})

    for i in range(20):
        ProductFactory.create(name_en=f"Shimano Stradic reel extra {i}")
    with django_assert_num_queries(2):
        client.get(SUGGESTIONS, {"q": "stradic"})


def test_the_endpoint_is_rate_limited(client: Client, settings: Settings) -> None:
    """Unauthenticated and fired on every keystroke: a cost has to sit somewhere."""
    # The throttle counts through the process-wide cache, which earlier tests in this
    # module have already spent requests against. The test settings leave every scope
    # without a rate, the way they switch axes off, so this supplies its own.
    cache.clear()
    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "DEFAULT_THROTTLE_RATES": {"search-suggestions": SUGGESTIONS_RATE},
    }
    limit = int(SUGGESTIONS_RATE.split("/")[0])
    for _ in range(limit):
        assert client.get(SUGGESTIONS, {"q": "reel"}).status_code == 200

    assert client.get(SUGGESTIONS, {"q": "reel"}).status_code == TOO_MANY_REQUESTS
