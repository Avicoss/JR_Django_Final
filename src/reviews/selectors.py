"""Read queries over reviews. Nothing here decides whether a review may be written."""

from django.db.models import QuerySet

from catalog.models import Product
from reviews.models import Review, ReviewStatus
from users.models import User


def list_published_reviews(product: Product) -> QuerySet[Review]:
    """What a visitor -- any visitor -- may read about one product, newest first.

    select_related("customer") is what keeps the author's name off a second query per
    row: the product page paginates this and prints a name on every one of them, and a
    page of reviews must not grow a query for every review on it.
    """
    return (
        Review.objects.filter(product=product, status=ReviewStatus.PUBLISHED)
        .select_related("customer")
        .order_by("-created_at", "-id")
    )


def get_customer_review(customer: User, product: Product) -> Review | None:
    """This customer's own review of this product, whatever its moderation state.

    The one review the unique constraint allows them, read back in whichever state it
    is in -- pending, published or rejected -- because the author is the one reader who
    is told all three, not only "published".
    """
    return Review.objects.filter(product=product, customer=customer).first()
