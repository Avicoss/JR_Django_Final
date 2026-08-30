"""GET/POST /api/products/<id>/reviews/, the two verbs techtask 3.7 names for it.

Reading is open to anyone -- GET, and the HEAD and OPTIONS that stand beside it -- the
same as the product page's own review list. POST calls
reviews.services.create_review, the same call reviews.views.review_create makes for the
storefront's form -- neither "delivered order required" nor "one review per product" is
decided anywhere in this file. Both of its refusals, NotEligible and AlreadyReviewed,
are not caught here: they propagate to core.api.exceptions.domain_exception_handler,
the one place a domain refusal becomes a response.
"""

from typing import Any, cast

from django.db.models import QuerySet
from drf_spectacular.utils import (
    OpenApiExample,
    OpenApiResponse,
    extend_schema,
    extend_schema_view,
)
from rest_framework import status
from rest_framework.generics import ListCreateAPIView, get_object_or_404
from rest_framework.permissions import IsAuthenticatedOrReadOnly
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.serializers import BaseSerializer

from catalog.models import Product
from core.api.serializers import ErrorResponseSerializer
from reviews.api.serializers import ReviewCreateSerializer, ReviewSerializer
from reviews.models import Review
from reviews.selectors import list_published_reviews
from reviews.services import create_review
from users.models import User


@extend_schema_view(
    # filters=False: this view sets no filterset_class or filterset_fields, so
    # DjangoFilterBackend, present only because it is the project's default, filters
    # nothing here -- and without this, generating its schema calls get_queryset(),
    # which reads self.kwargs["product_id"] and has no URL to take it from.
    get=extend_schema(responses={200: ReviewSerializer}, filters=False),
    post=extend_schema(
        request=ReviewCreateSerializer,
        responses={
            201: ReviewSerializer,
            403: OpenApiResponse(
                response=ErrorResponseSerializer,
                description=(
                    "No delivered order for this product exists on this account yet. "
                    'code: "not_eligible_to_review".'
                ),
            ),
            409: OpenApiResponse(
                response=ErrorResponseSerializer,
                description=(
                    'This account has already reviewed this product. code: "already_reviewed".'
                ),
            ),
        },
        examples=[
            OpenApiExample(
                "Review a product from a delivered order",
                value={"rating": 5, "body": "Held a two kilo pike without complaint."},
                request_only=True,
            ),
        ],
    ),
)
class ProductReviewListCreateView(ListCreateAPIView[Review]):
    # Reading is open, writing needs an account. Deliberately DRF's own class over a
    # get_permissions() branching on request.method == "GET": that spelling closed HEAD
    # and OPTIONS to anonymous visitors while GET stayed open, so a client that asks
    # what a public address supports was told to authenticate for a list it may read in
    # full. SAFE_METHODS, which is what IsAuthenticatedOrReadOnly consults, is the set
    # HTTP already defines for this and does not forget a verb.
    permission_classes = [IsAuthenticatedOrReadOnly]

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
            # IsAuthenticatedOrReadOnly has already refused an AnonymousUser by the
            # time create() runs: POST is not one of HTTP's safe methods.
            customer=cast(User, request.user),
            product=self.get_product(),
            rating=serializer.validated_data["rating"],
            body=serializer.validated_data["body"],
        )
        return Response(ReviewSerializer(review).data, status=status.HTTP_201_CREATED)
