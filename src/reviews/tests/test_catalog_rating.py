"""The rating catalog.selectors computes over this app's rows, without importing them.

catalog.selectors._PUBLISHED_REVIEW_STATUS repeats reviews.models.ReviewStatus.PUBLISHED's
value rather than importing it, the same way ordered_quantity there reads order_items
through a string relation instead of importing orders (see that module's note). This
file is the other half of that trade: the thing that notices if the two values ever
drift apart, and the tests that would otherwise live beside the annotation itself but
cannot, because they need this app's factories.
"""

import pytest

from catalog.selectors import _PUBLISHED_REVIEW_STATUS, get_storefront_products
from catalog.tests.factories import ProductFactory
from reviews.models import ReviewStatus
from reviews.tests.factories import ReviewFactory

pytestmark = pytest.mark.django_db


def test_catalogs_published_review_status_matches_the_reviews_model() -> None:
    assert _PUBLISHED_REVIEW_STATUS == ReviewStatus.PUBLISHED


def _rating_of(slug: str) -> tuple[float | None, int]:
    product = get_storefront_products().get(slug=slug)
    return product.avg_rating, product.review_count  # type: ignore[attr-defined]


def test_a_product_with_no_reviews_has_no_rating() -> None:
    product = ProductFactory.create(slug="unrated-rod")

    avg_rating, review_count = _rating_of(product.slug)

    assert avg_rating is None
    assert review_count == 0


def test_the_rating_averages_only_published_reviews() -> None:
    product = ProductFactory.create(slug="mixed-review-rod")
    ReviewFactory.create(product=product, rating=5, status=ReviewStatus.PUBLISHED)
    ReviewFactory.create(product=product, rating=3, status=ReviewStatus.PUBLISHED)
    ReviewFactory.create(product=product, rating=1, status=ReviewStatus.PENDING)
    ReviewFactory.create(product=product, rating=1, status=ReviewStatus.REJECTED)

    avg_rating, review_count = _rating_of(product.slug)

    assert review_count == 2
    assert avg_rating == 4
