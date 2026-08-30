"""GET/POST /api/products/<id>/reviews/: task 5.2's review resource.

Both verbs call straight into reviews.services and reviews.selectors -- see
reviews.api.views' module docstring -- so what belongs here is what is specific to the
API surface: that reading is open to anyone, that writing needs an authenticated,
eligible customer, that an email address never leaks into a public review, and that the
two refusals reviews.services already tests (no delivered order, already reviewed)
answer with sensible HTTP status codes rather than a raw 500.
"""

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from catalog.tests.factories import ProductFactory, ProductVariantFactory
from orders.models import OrderStatus
from orders.tests.factories import OrderFactory, OrderItemFactory
from reviews.models import Review, ReviewStatus
from reviews.tests.factories import ReviewFactory
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def _reviews_url(product_id: int) -> str:
    return f"/api/products/{product_id}/reviews/"


def _auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {AccessToken.for_user(user)}"}


def _delivered_order_for(customer: User, product_id: int) -> None:
    order = OrderFactory.create(customer=customer, status=OrderStatus.DELIVERED)
    variant = ProductVariantFactory.create(product_id=product_id)
    OrderItemFactory.create(order=order, variant=variant)


def test_the_list_answers_without_authentication() -> None:
    product = ProductFactory.create()
    ReviewFactory.create(product=product)

    response = APIClient().get(_reviews_url(product.pk))

    assert response.status_code == 200
    assert response.data["count"] == 1


def test_a_pending_review_does_not_show_in_the_public_list() -> None:
    product = ProductFactory.create()
    ReviewFactory.create(product=product, status=ReviewStatus.PENDING)

    response = APIClient().get(_reviews_url(product.pk))

    assert response.data["count"] == 0


def test_the_author_email_never_appears_in_the_response() -> None:
    product = ProductFactory.create()
    author = UserFactory.create(email="private-address@example.com", first_name="")
    ReviewFactory.create(product=product, customer=author)

    response = APIClient().get(_reviews_url(product.pk))

    assert "private-address@example.com" not in response.content.decode()
    assert "email" not in response.data["results"][0]


def test_an_unauthenticated_visitor_cannot_post_a_review() -> None:
    product = ProductFactory.create()

    response = APIClient().post(_reviews_url(product.pk), {"rating": 5, "body": "Great."})

    assert response.status_code == 401
    assert not Review.objects.exists()


def test_a_customer_without_a_delivered_order_is_refused() -> None:
    product = ProductFactory.create()
    customer = UserFactory.create()

    response = APIClient().post(
        _reviews_url(product.pk),
        {"rating": 5, "body": "Never actually got this."},
        headers=_auth(customer),
    )

    assert response.status_code == 403
    assert response.data["code"] == "not_eligible_to_review"
    assert not Review.objects.exists()


def test_a_customer_with_a_delivered_order_can_review() -> None:
    product = ProductFactory.create()
    customer = UserFactory.create()
    _delivered_order_for(customer, product.pk)

    response = APIClient().post(
        _reviews_url(product.pk),
        {"rating": 5, "body": "Excellent rod for the price."},
        headers=_auth(customer),
    )

    assert response.status_code == 201
    review = Review.objects.get(product=product, customer=customer)
    assert review.status == ReviewStatus.PENDING
    assert review.rating == 5


def test_reviewing_the_same_product_twice_is_refused() -> None:
    product = ProductFactory.create()
    customer = UserFactory.create()
    _delivered_order_for(customer, product.pk)
    ReviewFactory.create(product=product, customer=customer)

    response = APIClient().post(
        _reviews_url(product.pk),
        {"rating": 1, "body": "Second attempt."},
        headers=_auth(customer),
    )

    assert response.status_code == 409
    assert response.data["code"] == "already_reviewed"
    assert Review.objects.filter(product=product, customer=customer).count() == 1


@pytest.mark.parametrize("rating", [0, 6, -1])
def test_a_rating_outside_one_to_five_is_refused(rating: int) -> None:
    product = ProductFactory.create()
    customer = UserFactory.create()
    _delivered_order_for(customer, product.pk)

    response = APIClient().post(
        _reviews_url(product.pk), {"rating": rating, "body": "Whatever."}, headers=_auth(customer)
    )

    assert response.status_code == 400
    assert not Review.objects.exists()
