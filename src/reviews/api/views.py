"""GET/POST /api/products/<id>/reviews/, the two verbs techtask 3.7 names for it.

GET is open to anyone, the same as the product page's review list. POST calls
reviews.services.create_review, the same call reviews.views.review_create makes for the
storefront's form -- neither "delivered order required" nor "one review per product" is
decided anywhere in this file. Both of its refusals, NotEligible and AlreadyReviewed,
are not caught here: they propagate to core.api.exceptions.domain_exception_handler,
the one place a domain refusal becomes a response.
"""

from typing import Any, cast

from django.db.models import QuerySet
from rest_framework import status
from rest_framework.generics import ListCreateAPIView, get_object_or_404
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.serializers import BaseSerializer

from catalog.models import Product
from reviews.api.serializers import ReviewCreateSerializer, ReviewSerializer
from reviews.models import Review
from reviews.selectors import list_published_reviews
from reviews.services import create_review
from users.models import User


class ProductReviewListCreateView(ListCreateAPIView[Review]):
    def get_permissions(self) -> list[BasePermission]:
        if self.request.method == "GET":
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_serializer_class(self) -> type[BaseSerializer[Any]]:
        return ReviewCreateSerializer if self.request.method == "POST" else ReviewSerializer

    def get_product(self) -> Product:
        product: Product = get_object_or_404(Product.objects.active(), pk=self.kwargs["product_id"])
        return product

    def get_queryset(self) -> QuerySet[Review]:
        return list_published_reviews(self.get_product())

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # NotEligible and AlreadyReviewed propagate to
        # core.api.exceptions.domain_exception_handler rather than being caught here.
        review = create_review(
            # IsAuthenticated has already refused an AnonymousUser by the time
            # create() runs.
            customer=cast(User, request.user),
            product=self.get_product(),
            rating=serializer.validated_data["rating"],
            body=serializer.validated_data["body"],
        )
        return Response(ReviewSerializer(review).data, status=status.HTTP_201_CREATED)
