"""Creating an account and getting, spending and giving back a token pair.

Refreshing and signing out are simplejwt's own views, wired up in users.api.urls: with
ROTATE_REFRESH_TOKENS and BLACKLIST_AFTER_ROTATION on, they already do exactly what this
project wants and there is nothing project-specific about either.
"""

from typing import Any

from drf_spectacular.utils import OpenApiExample, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView

from core.api.serializers import ErrorResponseSerializer
from core.ratelimit import LoginRateThrottle, RegistrationRateThrottle
from users.api.serializers import (
    EmailTokenObtainPairSerializer,
    RegistrationSerializer,
    TokenPairSerializer,
)
from users.models import User
from users.services import register_user


@extend_schema(
    responses={
        200: TokenPairSerializer,
        401: OpenApiResponse(
            description=(
                "The address or the password is wrong. Both cases answer identically -- "
                '"No active account found with the given credentials" -- so the response '
                "cannot be used to learn which one it was."
            ),
        ),
        429: OpenApiResponse(
            response=ErrorResponseSerializer,
            description=(
                "Two refusals share this status and are told apart by `code`. "
                "`throttled` means this caller is asking too often, whether the "
                "credentials were right or wrong; `Retry-After` says for how long. "
                "`locked_out` means django-axes has shut this address out after repeated "
                "failed attempts (ADR 0013), and retrying immediately does not help -- "
                "the lockout holds for AXES_COOLOFF_HOURS regardless of whether the next "
                "attempt is correct."
            ),
        ),
    },
    examples=[
        OpenApiExample(
            "Sign in",
            value={"email": "olena@example.com", "password": "correct horse battery staple"},
            request_only=True,
        ),
        OpenApiExample(
            "Token pair",
            value={
                "access": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
                "refresh": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
            },
            response_only=True,
        ),
    ],
)
class LoginView(TokenObtainPairView):
    """Exchange an address and a password for an access and a refresh token.

    Throttled as well as counted by django-axes, because the two catch different things:
    axes stops a password being guessed against one account, and a caller working down a
    list of a thousand addresses never reaches its failure limit on any of them.
    """

    serializer_class = EmailTokenObtainPairSerializer
    throttle_classes = (LoginRateThrottle,)

    def get_serializer_context(self) -> dict[str, Any]:
        """Hand the serializer Django's request, not the DRF wrapper around it.

        simplejwt passes context["request"] straight to authenticate(), which is where
        django-axes counts the attempt. Axes writes its verdict onto whatever object it
        was given -- request.axes_locked_out -- and axes.middleware.AxesMiddleware reads
        that attribute back off the Django request on the way out to turn it into the 429.
        A DRF Request forwards attribute *reads* to the request it wraps but keeps
        *writes* to itself, so the flag set during authentication would be set on an
        object the middleware never looks at: the lockout would still be enforced, since
        the backend refuses the attempt regardless, but the client would be told 401 by
        the token view instead of 429 by axes, and the storefront and the API would answer
        the same lockout two different ways.
        """
        return {**super().get_serializer_context(), "request": self.request._request}


class RegisterView(GenericAPIView[User]):
    """Create an account, or say the same thing when the address already has one.

    201 either way, with no body, and that is not a white lie: what the caller asked for
    is an account for this address, and after this call there is one. Which of the two
    branches ran is the single fact this endpoint exists to not disclose -- see
    users.services.register_user, and users.tests.test_registration for the same rule
    proved on the web form.

    Authentication is switched off rather than left to the defaults so that a caller who
    happens to be holding a storefront session is not put through DRF's CSRF check on the
    way to an endpoint that reads nothing from that session.

    The throttle's bucket is shared with the storefront's registration form, which creates
    an account through the same service: an allowance spent here is spent there too. See
    core.ratelimit.RegistrationRateThrottle.
    """

    serializer_class = RegistrationSerializer
    permission_classes = (AllowAny,)
    authentication_classes = ()
    throttle_classes = (RegistrationRateThrottle,)

    @extend_schema(
        responses={
            201: OpenApiResponse(
                description=(
                    "An account now exists for this address. No body: which of the two "
                    "possible outcomes occurred is the one fact this endpoint does not "
                    "disclose."
                ),
            ),
            400: OpenApiResponse(
                description=(
                    "The password fails Django's own validators -- too short, too common "
                    "or too close to the address -- the same rules the storefront's "
                    "registration form is held to. Standard field-error shape: "
                    '`{"password": [messages]}`.'
                ),
            ),
            429: OpenApiResponse(
                response=ErrorResponseSerializer,
                description=(
                    "This caller has created, or tried to create, too many accounts; "
                    "`code` is `throttled` and `Retry-After` says for how long. The "
                    "allowance is shared with the storefront's registration form, which "
                    "creates an account through the same service."
                ),
            ),
        },
        examples=[
            OpenApiExample(
                "Register",
                value={"email": "olena@example.com", "password": "correct horse battery staple"},
                request_only=True,
            ),
        ],
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        register_user(serializer.validated_data["email"], serializer.validated_data["password"])
        return Response(status=status.HTTP_201_CREATED)
