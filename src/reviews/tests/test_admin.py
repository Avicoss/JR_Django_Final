"""The moderator's two buttons: publish, and take back down.

The rating a product shows is computed from published reviews and never stored
(catalog.selectors.get_storefront_products), so the interesting assertion here is not
only that the action changes a status column -- it is that the very next read of the
product's rating already reflects it, with nothing to recompute or invalidate.
"""

import pytest
from django.test import Client

from catalog.selectors import get_storefront_products
from reviews.models import Review, ReviewStatus
from reviews.tests.factories import ReviewFactory
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

REVIEW_LIST_URL = "/admin/reviews/review/"


def an_administrator() -> Client:
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(staff)
    return client


def _act(client: Client, action: str, *reviews: Review) -> object:
    return client.post(
        REVIEW_LIST_URL,
        {
            "action": action,
            "_selected_action": [str(review.pk) for review in reviews],
            "index": "0",
        },
        follow=True,
        headers={"accept-language": "en"},
    )


def test_publishing_a_pending_review_makes_it_count_towards_the_rating() -> None:
    review = ReviewFactory.create(status=ReviewStatus.PENDING, rating=5)

    _act(an_administrator(), "publish_selected_reviews", review)

    review.refresh_from_db()
    assert review.status == ReviewStatus.PUBLISHED
    product = get_storefront_products().get(pk=review.product_id)
    assert product.review_count == 1  # type: ignore[attr-defined]
    assert product.avg_rating == 5  # type: ignore[attr-defined]


def test_rejecting_a_published_review_removes_it_from_the_rating_immediately() -> None:
    kept = ReviewFactory.create(rating=4)
    dropped = ReviewFactory.create(product=kept.product, rating=2)

    _act(an_administrator(), "reject_selected_reviews", dropped)

    dropped.refresh_from_db()
    assert dropped.status == ReviewStatus.REJECTED
    product = get_storefront_products().get(pk=kept.product_id)
    assert product.review_count == 1  # type: ignore[attr-defined]
    assert product.avg_rating == 4  # type: ignore[attr-defined]


def test_a_review_cannot_be_added_from_the_admin() -> None:
    # A review typed in here would carry no purchase behind it.
    assert an_administrator().get(f"{REVIEW_LIST_URL}add/").status_code == 403


def test_the_change_form_offers_no_way_to_rewrite_a_customers_words() -> None:
    review = ReviewFactory.create()

    page = an_administrator().get(f"{REVIEW_LIST_URL}{review.pk}/change/")

    editable = set(page.context["adminform"].form.fields)
    assert not editable & {"rating", "body", "status", "product", "customer"}
