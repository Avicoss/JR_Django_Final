from factory.declarations import SubFactory
from factory.django import DjangoModelFactory

from catalog.tests.factories import ProductFactory
from reviews.models import Review, ReviewStatus
from users.tests.factories import UserFactory


class ReviewFactory(DjangoModelFactory[Review]):
    class Meta:
        model = Review

    product = SubFactory(ProductFactory)
    customer = SubFactory(UserFactory)
    rating = 5
    body = "Does exactly what it says on the box."
    # Published by default: most tests that reach for a review want one that is
    # visible, and the ones about moderation itself say otherwise explicitly.
    status = ReviewStatus.PUBLISHED
