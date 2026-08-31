"""The reviews section as a visitor actually meets it: on the product page itself.

Composed in by reviews.templatetags.reviews_tags.product_reviews, not by a route of its
own -- there is no reviews-only page, only a section of the product page catalog.views
already renders.
"""

import pytest
from django.test import Client
from pytest_django.fixtures import DjangoAssertNumQueries

from catalog.models import ProductVariant
from catalog.tests.factories import ProductFactory, ProductVariantFactory
from orders.models import OrderStatus
from orders.tests.factories import OrderFactory, OrderItemFactory
from reviews.models import ReviewStatus
from reviews.tests.factories import ReviewFactory
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def _url(slug: str) -> str:
    return f"/en/product/{slug}/"


def _signed_in_client(customer: User) -> Client:
    client = Client()
    client.force_login(customer)
    return client


def _delivered_order(customer: User, variant: ProductVariant) -> None:
    order = OrderFactory.create(customer=customer, status=OrderStatus.DELIVERED)
    OrderItemFactory.create(order=order, variant=variant)


def test_a_published_review_is_visible_to_anybody() -> None:
    product = ProductFactory.create(slug="visible-review-rod")
    ReviewFactory.create(product=product, body="Landed a pike on the first cast.")

    body = Client().get(_url("visible-review-rod")).content.decode()

    assert "Landed a pike on the first cast." in body


def test_a_pending_review_is_invisible_to_anybody_but_its_author() -> None:
    product = ProductFactory.create(slug="pending-review-rod")
    review = ReviewFactory.create(
        product=product, status=ReviewStatus.PENDING, body="Only I should see this."
    )

    stranger_body = Client().get(_url("pending-review-rod")).content.decode()
    author_response = _signed_in_client(review.customer).get(_url("pending-review-rod"))
    author_body = author_response.content.decode()

    assert "Only I should see this." not in stranger_body
    assert "Only I should see this." in author_body


def test_the_form_is_absent_for_an_anonymous_visitor() -> None:
    ProductFactory.create(slug="anon-no-form-rod")

    body = Client().get(_url("anon-no-form-rod")).content.decode()

    assert 'action="/en/product/anon-no-form-rod/review/"' not in body


def test_the_form_is_absent_for_a_customer_who_has_not_received_the_product() -> None:
    ProductFactory.create(slug="ineligible-no-form-rod")
    customer = UserFactory.create()

    body = _signed_in_client(customer).get(_url("ineligible-no-form-rod")).content.decode()

    assert 'action="/en/product/ineligible-no-form-rod/review/"' not in body


def test_the_form_appears_for_a_customer_who_received_the_product() -> None:
    variant = ProductVariantFactory.create(product__slug="eligible-form-rod")
    customer = UserFactory.create()
    _delivered_order(customer, variant)

    body = _signed_in_client(customer).get(_url("eligible-form-rod")).content.decode()

    assert 'action="/en/product/eligible-form-rod/review/"' in body


def test_a_customer_who_already_reviewed_sees_their_own_review_and_not_the_form() -> None:
    variant = ProductVariantFactory.create(product__slug="already-reviewed-rod")
    customer = UserFactory.create()
    _delivered_order(customer, variant)
    ReviewFactory.create(
        product=variant.product,
        customer=customer,
        status=ReviewStatus.PENDING,
        body="My own review, still waiting.",
    )

    body = _signed_in_client(customer).get(_url("already-reviewed-rod")).content.decode()

    assert "My own review, still waiting." in body
    assert 'action="/en/product/already-reviewed-rod/review/"' not in body


def test_reviews_paginate_with_a_total_order() -> None:
    product = ProductFactory.create(slug="paginated-review-rod")
    for index in range(12):
        ReviewFactory.create(product=product, body=f"Review number {index}.")

    first_page = Client().get(_url("paginated-review-rod")).content.decode()
    second_page = Client().get(_url("paginated-review-rod"), {"reviews_page": 2}).content.decode()

    lines = [f"Review number {index}." for index in range(12)]
    first_page_reviews = {line for line in lines if line in first_page}
    second_page_reviews = {line for line in lines if line in second_page}
    assert first_page_reviews.isdisjoint(second_page_reviews)
    assert len(first_page_reviews) + len(second_page_reviews) == 12


@pytest.mark.parametrize(
    ("review_count", "expected_queries"),
    [
        # Zero costs one query less than one or twenty: Paginator's own slice on an
        # empty page (low_mark == high_mark) short-circuits before reaching the
        # database at all (Query.set_limits -> set_empty), so there is no row-fetch
        # query to run in the first place. From one review upward the count is flat.
        (0, 5),
        (1, 6),
        (20, 6),
    ],
)
def test_the_query_count_does_not_grow_with_the_number_of_reviews(
    review_count: int,
    expected_queries: int,
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    product = ProductFactory.create(slug=f"query-flat-review-rod-{review_count}")
    for _ in range(review_count):
        ReviewFactory.create(product=product)

    with django_assert_num_queries(expected_queries):
        Client().get(_url(product.slug))
