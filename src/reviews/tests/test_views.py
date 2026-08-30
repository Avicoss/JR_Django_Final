"""The POST endpoint a customer's review form submits to.

Everything the service layer refuses has to come back as a page a customer can read,
not a 500 and not a silent no-op -- and the double click has to behave the way every
other write in this project does: the second submission is told something, not left to
guess from a form that looks like it did nothing.
"""

import pytest
from django.test import Client

from catalog.models import ProductVariant
from catalog.tests.factories import ProductFactory, ProductVariantFactory
from orders.models import OrderStatus
from orders.tests.factories import OrderFactory, OrderItemFactory
from reviews.models import Review, ReviewStatus
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def _review_url(slug: str) -> str:
    return f"/en/product/{slug}/review/"


def _signed_in_client(customer: User) -> Client:
    client = Client()
    client.force_login(customer)
    return client


def _delivered_order(customer: User, variant: ProductVariant) -> None:
    order = OrderFactory.create(customer=customer, status=OrderStatus.DELIVERED)
    OrderItemFactory.create(order=order, variant=variant)


def test_an_anonymous_visitor_is_sent_to_sign_in() -> None:
    ProductFactory.create(slug="anon-review-rod")

    response = Client().post(_review_url("anon-review-rod"), {"rating": 5, "body": "x"})

    assert response.status_code == 302
    assert "/account/login/" in response.headers["Location"]
    assert not Review.objects.exists()


def test_the_endpoint_refuses_get() -> None:
    ProductFactory.create(slug="get-review-rod")
    customer = UserFactory.create()

    response = _signed_in_client(customer).get(_review_url("get-review-rod"))

    assert response.status_code == 405


def test_an_eligible_customer_leaves_a_review_awaiting_moderation() -> None:
    variant = ProductVariantFactory.create(product__slug="eligible-review-rod")
    customer = UserFactory.create()
    _delivered_order(customer, variant)

    response = _signed_in_client(customer).post(
        _review_url("eligible-review-rod"),
        {"rating": 5, "body": "Landed a 4 kg carp with it."},
        follow=True,
    )

    review = Review.objects.get(product=variant.product, customer=customer)
    assert review.status == ReviewStatus.PENDING
    assert review.rating == 5
    assert "awaiting moderation" in response.content.decode().lower()


def test_a_customer_who_never_received_the_product_is_refused() -> None:
    ProductFactory.create(slug="never-delivered-rod")
    customer = UserFactory.create()

    response = _signed_in_client(customer).post(
        _review_url("never-delivered-rod"),
        {"rating": 5, "body": "Never actually got this."},
        follow=True,
    )

    assert not Review.objects.exists()
    assert "may review it" in response.content.decode().lower()


def test_a_second_submission_is_told_the_review_already_exists() -> None:
    variant = ProductVariantFactory.create(product__slug="twice-reviewed-rod")
    customer = UserFactory.create()
    _delivered_order(customer, variant)
    client = _signed_in_client(customer)
    client.post(_review_url("twice-reviewed-rod"), {"rating": 5, "body": "First."})

    response = client.post(
        _review_url("twice-reviewed-rod"), {"rating": 1, "body": "Second."}, follow=True
    )

    assert Review.objects.filter(product=variant.product, customer=customer).count() == 1
    assert "already reviewed" in response.content.decode().lower()


def test_a_rating_outside_the_form_choices_is_rejected_without_reaching_the_database() -> None:
    variant = ProductVariantFactory.create(product__slug="out-of-range-rod")
    customer = UserFactory.create()
    _delivered_order(customer, variant)

    response = _signed_in_client(customer).post(
        _review_url("out-of-range-rod"), {"rating": 9, "body": "x"}, follow=True
    )

    assert not Review.objects.exists()
    assert response.status_code == 200
