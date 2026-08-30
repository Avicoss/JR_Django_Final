"""The purchase check, and what happens on either side of it.

ADR 0009 makes the variant the sellable unit, but techtask 3.2 asks for a review of the
product a customer has actually received, so the rule under test is narrower than "has
an order": it is "has a delivered order holding any variant of this product", and every
status short of delivered -- pending, paid, shipped, cancelled -- has to fail it, not
only the obvious "never ordered it at all".
"""

import pytest
from django.db import IntegrityError

from catalog.models import ProductVariant
from catalog.tests.factories import ProductFactory, ProductVariantFactory
from orders.models import OrderStatus
from orders.tests.factories import OrderFactory, OrderItemFactory
from reviews.models import Review, ReviewStatus
from reviews.services import AlreadyReviewed, NotEligible, can_review, create_review
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def _order_holding(customer: User, variant: ProductVariant, status: str) -> None:
    order = OrderFactory.create(customer=customer, status=status)
    OrderItemFactory.create(order=order, variant=variant)


@pytest.mark.parametrize(
    "status",
    [OrderStatus.PENDING, OrderStatus.PAID, OrderStatus.SHIPPED, OrderStatus.CANCELLED],
)
def test_a_review_is_refused_short_of_a_delivered_order(status: str) -> None:
    customer = UserFactory.create()
    variant = ProductVariantFactory.create()
    _order_holding(customer, variant, status)

    assert can_review(customer, variant.product) is False
    with pytest.raises(NotEligible):
        create_review(customer=customer, product=variant.product, rating=5, body="Great rod.")
    assert not Review.objects.exists()


def test_a_review_is_refused_with_no_order_at_all() -> None:
    customer = UserFactory.create()
    product = ProductFactory.create()

    assert can_review(customer, product) is False
    with pytest.raises(NotEligible):
        create_review(customer=customer, product=product, rating=4, body="Never bought it.")


def test_a_delivered_order_earns_the_right_to_review() -> None:
    customer = UserFactory.create()
    variant = ProductVariantFactory.create()
    _order_holding(customer, variant, OrderStatus.DELIVERED)

    assert can_review(customer, variant.product) is True
    review = create_review(
        customer=customer, product=variant.product, rating=4, body="Reliable rod."
    )

    assert review.status == ReviewStatus.PENDING
    assert review.rating == 4


def test_any_purchased_variant_of_the_product_earns_the_right_to_review() -> None:
    """ADR 0009: the customer bought a variant, but the review is about the product."""
    product = ProductFactory.create()
    bought = ProductVariantFactory.create(product=product, sku="BOUGHT-VARIANT")
    ProductVariantFactory.create(product=product, sku="OTHER-VARIANT")
    customer = UserFactory.create()
    _order_holding(customer, bought, OrderStatus.DELIVERED)

    assert can_review(customer, product) is True


def test_a_delivered_order_for_a_different_product_earns_nothing() -> None:
    customer = UserFactory.create()
    delivered_elsewhere = ProductVariantFactory.create()
    _order_holding(customer, delivered_elsewhere, OrderStatus.DELIVERED)
    other_product = ProductFactory.create()

    assert can_review(customer, other_product) is False


def test_a_second_review_of_the_same_product_is_refused() -> None:
    customer = UserFactory.create()
    variant = ProductVariantFactory.create()
    _order_holding(customer, variant, OrderStatus.DELIVERED)
    create_review(customer=customer, product=variant.product, rating=5, body="First word.")

    with pytest.raises(AlreadyReviewed):
        create_review(customer=customer, product=variant.product, rating=1, body="Second word.")
    assert Review.objects.filter(product=variant.product, customer=customer).count() == 1


def test_the_database_refuses_a_second_review_written_around_the_service() -> None:
    """The unique constraint, not the service's own pre-check, is what actually holds."""
    customer = UserFactory.create()
    product = ProductFactory.create()
    Review.objects.create(product=product, customer=customer, rating=3, body="First.")

    with pytest.raises(IntegrityError):
        Review.objects.create(product=product, customer=customer, rating=5, body="Second.")


@pytest.mark.parametrize("rating", [0, 6, -1])
def test_the_database_refuses_a_rating_outside_one_to_five(rating: int) -> None:
    product = ProductFactory.create()
    customer = UserFactory.create()

    with pytest.raises(IntegrityError):
        Review.objects.create(product=product, customer=customer, rating=rating, body="x")
