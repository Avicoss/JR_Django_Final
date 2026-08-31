"""Writing a review: the one place the fact of a purchase is turned into permission.

`can_review` is called twice in the life of one review -- once to decide whether the
product page shows the form at all, and once more inside `create_review` to decide
whether the POST behind that form is honoured -- and it is the same function both times.
A page that asked the question one way and a service that enforced it another would let
the two drift, and the drift that matters is the one where the page hides the form and
the service would have refused anyway: harmless. The other direction, where the page
offers a form the service was never going to honour, is the one a customer notices.
"""

import psycopg
from django.db import IntegrityError, transaction

from catalog.models import Product
from core.exceptions import DomainError
from orders.models import OrderItem, OrderStatus
from reviews.models import Review, ReviewStatus
from users.models import User

# Recognised by name out of the driver's diagnostics below, the same technique
# orders.services._refused_by uses for the order's own idempotency key: a duplicate
# review has to be told apart from any other constraint this insert could still hit.
REVIEW_UNIQUE_CONSTRAINT = "review_one_per_product_customer"


class ReviewRefused(DomainError):
    """The shop declined to record this review, and the customer can be told why."""


class NotEligible(ReviewRefused):
    """No delivered order of this customer's holds a variant of this product.

    Paid, shipped, even refunded after delivery -- none of them is enough. Delivered is
    the one status that means the product is in the customer's hands, and a review of
    something never seen is worth exactly as much as a review of something never bought.
    """


class AlreadyReviewed(ReviewRefused):
    """This customer has already reviewed this product, in whichever state it is in."""


def can_review(customer: User, product: Product) -> bool:
    """Has this customer received a delivered order holding any variant of this product.

    Any variant answers it: ADR 0009 makes the variant the sellable unit but the review
    is about the product, so a customer who bought the 330 cm rod may review the product
    page the 360 cm rod's review sits on too.
    """
    return OrderItem.objects.filter(
        order__customer=customer,
        order__status=OrderStatus.DELIVERED,
        variant__product=product,
    ).exists()


def create_review(*, customer: User, product: Product, rating: int, body: str) -> Review:
    """Record a review, or refuse to, and never do anything in between.

    Raises NotEligible if no delivered order of this customer's holds the product, and
    AlreadyReviewed if the unique constraint below has already seen this pair -- the
    database's answer, not a SELECT taken first and trusted: two submissions racing each
    other are resolved by the constraint the same way two checkouts racing on one
    idempotency key are in orders.services.place_order.
    """
    if not can_review(customer, product):
        raise NotEligible(f"{customer} has no delivered order holding {product}.")
    try:
        with transaction.atomic():
            return Review.objects.create(
                product=product,
                customer=customer,
                rating=rating,
                body=body,
                status=ReviewStatus.PENDING,
            )
    except IntegrityError as error:
        if _refused_by(error) != REVIEW_UNIQUE_CONSTRAINT:
            raise
        raise AlreadyReviewed(f"{customer} has already reviewed {product}.") from error


def publish_review(review_id: int) -> None:
    """A moderator's decision that a review may be read by everyone."""
    Review.objects.filter(pk=review_id).update(status=ReviewStatus.PUBLISHED)


def reject_review(review_id: int) -> None:
    """A moderator's decision that a review may not -- or may no longer -- be read.

    The same action whether the review was still pending or already published: pulling
    a published review back is exactly this, and the rating it contributed stops
    counting the moment this runs, because the average is computed from published rows
    and never stored.
    """
    Review.objects.filter(pk=review_id).update(status=ReviewStatus.REJECTED)


def _refused_by(error: IntegrityError) -> str | None:
    """The constraint PostgreSQL named when it refused a write, if it named one.

    The same three lines as orders.services._refused_by and inventory.services'
    counterpart, and deliberately not shared with either: a utility module holding one
    function each of three callers needs once is the worse of the two trades.
    """
    cause = error.__cause__
    return cause.diag.constraint_name if isinstance(cause, psycopg.Error) else None
