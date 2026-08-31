"""What GET and POST /api/products/<id>/reviews/ carry.

Neither serializer decides whether a review may exist. Reading is unrestricted the same
way the product page's review list is; writing is settled by reviews.services.
create_review, which is where "a delivered order is required" and "one review per
product" actually live.
"""

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from reviews.models import Review

# The label shown for an author who left no first name, matching
# templates/reviews/partials/reviews_section.html's fallback so a review reads the same
# whichever client rendered it.
_FALLBACK_AUTHOR = _("Verified buyer")


class ReviewSerializer(serializers.ModelSerializer[Review]):
    """One published review, or the one just created, as a customer may read it back.

    customer_name and not customer_email: an email address is account data, not
    something the shop hands to every visitor reading a product's reviews.
    """

    customer_name = serializers.SerializerMethodField()

    class Meta:
        model = Review
        fields = ["id", "customer_name", "rating", "body", "created_at"]
        read_only_fields = fields

    def get_customer_name(self, review: Review) -> str:
        return review.customer.first_name or str(_FALLBACK_AUTHOR)


class ReviewCreateSerializer(serializers.Serializer[Review]):
    """A rating and a comment -- what reviews.forms.ReviewForm asks a browser for too.

    Not a ModelSerializer over Review: the product and the customer are never taken
    from the body (they come from the URL and from the authenticated request), and the
    status is never a caller's to set.
    """

    rating = serializers.IntegerField(min_value=1, max_value=5)
    body = serializers.CharField()
