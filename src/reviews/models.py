"""A customer's rating and comment about a product, made after the product arrived.

Attached to the product and not to the variant. ADR 0009 makes the variant the sellable
unit -- price, stock and the order line all point at it -- but a review reads the same
whichever spool size or rod length was bought, and a customer who has any variant of a
product in hand has an opinion about the product page they are standing on, not about a
row in the price list. Splitting reviews by variant would ask a customer who bought the
390 cm rod to write nothing about the 360 cm review already sitting on the same page.

The purchase check itself lives in reviews.services, not here: a model has no business
reading the orders table, and `can_review` is a rule about when a review may be created,
not a fact this row can hold once it exists.
"""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from catalog.models import Product
from core.models import TimestampedModel

# The row-level CHECK below is what actually refuses an out-of-range rating; a form
# choice list only decides what a browser offers, and a client that posts straight to
# this view for a rating outside the choices it displayed does not get an extra vote.
RATING_CHOICES = [(value, str(value)) for value in range(1, 6)]


class ReviewStatus(models.TextChoices):
    # A review is written by a customer and read by every other one, so the shop is
    # answerable for what it publishes -- an unmoderated review makes the first reader
    # of somebody else's insult the shop's own moderator. Nothing publishes itself.
    PENDING = "pending", _("Awaiting moderation")
    PUBLISHED = "published", _("Published")
    REJECTED = "rejected", _("Rejected")


class Review(TimestampedModel):
    """One customer's rating and comment about one product, moderated before it shows.

    PROTECT on both foreign keys, the same choice ADR 0010's neighbourhood makes for
    Order.customer: a product or a customer that already has reviews attached is not a
    row to cascade away, and the shop's own record of what was said stays intact even
    once the product is discontinued or the account is gone.
    """

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="reviews")
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="reviews"
    )
    rating = models.PositiveSmallIntegerField(choices=RATING_CHOICES)
    body = models.TextField()
    status = models.CharField(
        max_length=10, choices=ReviewStatus.choices, default=ReviewStatus.PENDING
    )

    class Meta:
        # Newest first, the same tie-break as Order and Product: two reviews posted in
        # the same second must still come back in the same sequence on every page.
        ordering = ["-created_at", "-id"]
        constraints = [
            # One review per customer per product (not per variant -- ADR 0009's
            # reasoning applied here too), so the average cannot be padded by posting
            # again. Named rather than left to unique_together, the same reason
            # Order.idempotency_key's constraint is named: a caller has to recognise
            # this one refusal out of psycopg's diagnostics.
            models.UniqueConstraint(
                fields=["product", "customer"], name="review_one_per_product_customer"
            ),
            # The database's half of the 1..5 rule. RATING_CHOICES is the form's half,
            # and a client that skips the form entirely does not get to skip this one.
            models.CheckConstraint(
                condition=models.Q(rating__gte=1, rating__lte=5),
                name="review_rating_between_one_and_five",
            ),
        ]
        indexes = [
            # The product page's published list and catalog.selectors' rating aggregate
            # both filter by product and status and both need the rows ordered the same
            # way the page prints them.
            models.Index(
                fields=["product", "status", "-created_at", "-id"], name="review_product_status_idx"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.product} — {self.customer} ({self.rating})"
