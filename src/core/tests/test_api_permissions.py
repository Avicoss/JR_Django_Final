"""Who may call every address this API answers, on every verb it answers it with.

Task 5.3's sweep, deliberately in one file: the property is a property of the surface as
a whole -- that no address, on no verb, hands one customer another customer's data --
and a table kept in one place is a table somebody extends when they add a resource.
What is specific to a single resource (that a cancelled order releases its stock, that a
cart totals correctly) stays in that module's own test file.

Three callers ask for everything: nobody at all, a signed-in customer who owns none of
it, and the owner. Past the matrix are the questions a permission class on its own does
not answer -- that a stranger's order and an order that does not exist are
indistinguishable, that naming somebody else in the body of a POST does not hand them
the object, that a review never carries its author's address, and that HEAD and OPTIONS
are held to the rule of the GET they stand in for rather than to a rule of their own.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.request import Request
from rest_framework.test import APIClient, APIRequestFactory
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import AccessToken

from cart.services import add_to_cart, get_or_create_cart
from catalog.models import Product, ProductVariant
from catalog.tests.factories import ProductFactory, ProductVariantFactory
from inventory.models import MovementKind
from inventory.services import record_movement
from orders.api.permissions import IsOrderOwner
from orders.models import Order, OrderStatus
from orders.tests.factories import OrderFactory, OrderItemFactory
from reviews.models import Review, ReviewStatus
from reviews.tests.factories import ReviewFactory
from shipping.services import SELF_PICKUP
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

# Every address that is nobody's business but the account holder's, on every verb it
# answers. Written out rather than derived from the urlconf: the point of the list is to
# say what the intended answer is, and a list derived from the code under test would
# agree with that code however wrong it became.
PRIVATE = [
    ("get", "/api/cart/"),
    ("head", "/api/cart/"),
    ("options", "/api/cart/"),
    ("post", "/api/cart/"),
    ("patch", "/api/cart/"),
    ("delete", "/api/cart/"),
    ("delete", "/api/cart/items/{sku}/"),
    ("get", "/api/orders/"),
    ("head", "/api/orders/"),
    ("options", "/api/orders/"),
    ("post", "/api/orders/"),
    ("get", "/api/orders/{number}/"),
    ("head", "/api/orders/{number}/"),
    ("options", "/api/orders/{number}/"),
    ("put", "/api/orders/{number}/"),
    ("patch", "/api/orders/{number}/"),
    ("delete", "/api/orders/{number}/"),
    ("post", "/api/products/{product_id}/reviews/"),
]

# The catalogue and a product's published reviews, which the storefront shows to a
# visitor who has not signed in either. OPTIONS and HEAD belong here next to GET: a
# public address that refuses to say what it supports is not public, and telling an
# anonymous caller to authenticate for a list it may read in full is the defect this
# row set was added to catch.
PUBLIC = [
    (method, path)
    for path in (
        "/api/products/",
        "/api/products/{product_id}/",
        "/api/products/{product_id}/reviews/",
    )
    for method in ("get", "head", "options")
]

DELIVERY_BODY = {
    "contact_email": "olena@example.com",
    "contact_phone": "+380501112233",
    "recipient_name": "Olena Kravets",
    "recipient_phone": "+380504445566",
    "region": "Lvivska",
    "city": "Lviv",
    "street": "Svobody",
    "building": "5",
    "apartment": "",
    "postal_code": "79000",
    # Free and address-independent, so a test about access is not also a test about
    # whether a courier reaches an address it made up.
    "shipping_method": SELF_PICKUP,
}


class Surface:
    """The objects the addresses above are formatted with, and the two callers."""

    def __init__(self) -> None:
        self.owner: User = UserFactory.create(email="owner@example.com")
        self.stranger: User = UserFactory.create(email="stranger@example.com")
        self.product: Product = ProductFactory.create()
        self.variant: ProductVariant = ProductVariantFactory.create(product=self.product)
        self.order: Order = OrderFactory.create(customer=self.owner, status=OrderStatus.PENDING)

    def path(self, template: str) -> str:
        return template.format(
            sku=self.variant.sku, number=self.order.number, product_id=self.product.pk
        )


@pytest.fixture
def surface() -> Surface:
    return Surface()


def _auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {AccessToken.for_user(user)}"}


def _call(method: str, path: str, user: User | None = None) -> Any:
    headers = _auth(user) if user is not None else {}
    return getattr(APIClient(), method)(path, headers=headers)


def _delivered_order_for(customer: User, product: Product) -> None:
    order = OrderFactory.create(customer=customer, status=OrderStatus.DELIVERED)
    OrderItemFactory.create(order=order, variant=ProductVariantFactory.create(product=product))


def _cart_ready_to_order(customer: User) -> ProductVariant:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, 5)
    add_to_cart(get_or_create_cart(customer, SessionStore()), variant, 1)
    return variant


@pytest.mark.parametrize(("method", "template"), PRIVATE)
def test_no_verb_of_a_private_address_answers_an_anonymous_caller(
    surface: Surface, method: str, template: str
) -> None:
    response = _call(method, surface.path(template))

    assert response.status_code == 401


@pytest.mark.parametrize(("method", "template"), PUBLIC)
def test_every_verb_of_a_public_address_answers_an_anonymous_caller(
    surface: Surface, method: str, template: str
) -> None:
    response = _call(method, surface.path(template))

    assert response.status_code == 200


@pytest.mark.parametrize("method", ["get", "head", "put", "patch", "delete"])
def test_a_stranger_reaches_no_verb_of_another_customer_s_order(
    surface: Surface, method: str
) -> None:
    response = _call(method, surface.path("/api/orders/{number}/"), surface.stranger)

    assert response.status_code == 404
    surface.order.refresh_from_db()
    assert surface.order.status == OrderStatus.PENDING


@pytest.mark.parametrize("method", ["get", "head", "put", "patch", "delete", "options"])
def test_a_stranger_s_order_answers_exactly_as_a_number_that_does_not_exist(
    surface: Surface, method: str
) -> None:
    """Otherwise the pair of answers is an oracle: a caller comparing them learns which
    order numbers exist, one guess at a time, without ever reading one.
    """
    someone_else_s = _call(method, surface.path("/api/orders/{number}/"), surface.stranger)
    invented = _call(method, "/api/orders/NOSUCHORDER1/", surface.stranger)

    assert someone_else_s.status_code == invented.status_code
    assert someone_else_s.content == invented.content


@pytest.mark.parametrize("method", ["get", "head", "put", "patch", "delete", "options"])
def test_the_owner_reaches_every_verb_of_their_own_order(surface: Surface, method: str) -> None:
    response = _call(method, surface.path("/api/orders/{number}/"), surface.owner)

    assert response.status_code == 200


def test_options_on_an_order_answers_the_owner_and_a_stranger_alike(
    surface: Surface,
) -> None:
    """OPTIONS is answered before any object is fetched, so it cannot 404 on a stranger,
    and orders.api.metadata.OrderMetadata leaves PUT undescribed for owner and stranger
    alike -- there is no order field left in the reply for a stranger to be told apart
    from the owner by. See test_api_schema.py for PUT's own field list being gone.
    """
    owner = _call("options", surface.path("/api/orders/{number}/"), surface.owner)
    stranger = _call("options", surface.path("/api/orders/{number}/"), surface.stranger)

    assert owner.status_code == stranger.status_code == 200
    assert "actions" not in owner.data
    assert "actions" not in stranger.data
    # A metadata response is not the place for a bookkeeping column either -- it never
    # was, and dropping PUT's field list from the reply does not retire this check.
    assert "idempotency_key" not in owner.content.decode()


def test_a_stranger_clearing_their_own_cart_leaves_another_customer_s_alone(
    surface: Surface,
) -> None:
    record_movement(surface.variant, MovementKind.RECEIPT, 5)
    add_to_cart(get_or_create_cart(surface.owner, SessionStore()), surface.variant, 2)

    cleared = _call("delete", "/api/cart/", surface.stranger)

    assert cleared.status_code == 200
    assert cleared.data["item_count"] == 0
    owner_reads = _call("get", "/api/cart/", surface.owner)
    assert owner_reads.data["item_count"] == 2


def test_naming_another_customer_in_the_order_body_does_not_place_the_order_for_them(
    surface: Surface,
) -> None:
    _cart_ready_to_order(surface.owner)

    response = APIClient().post(
        "/api/orders/",
        {**DELIVERY_BODY, "customer": surface.stranger.pk, "status": OrderStatus.PAID},
        headers={**_auth(surface.owner), "Idempotency-Key": "a-test-idempotency-key"},
    )

    assert response.status_code == 201
    placed = Order.objects.get(number=response.data["number"])
    assert placed.customer_id == surface.owner.pk
    assert placed.status == OrderStatus.PENDING


def test_naming_another_customer_in_the_review_body_does_not_credit_them_with_it(
    surface: Surface,
) -> None:
    _delivered_order_for(surface.owner, surface.product)

    response = APIClient().post(
        f"/api/products/{surface.product.pk}/reviews/",
        {
            "rating": 5,
            "body": "Held a two kilo pike without complaint.",
            "customer": surface.stranger.pk,
            "status": ReviewStatus.PUBLISHED,
        },
        headers=_auth(surface.owner),
    )

    assert response.status_code == 201
    written = Review.objects.get(pk=response.data["id"])
    assert written.customer_id == surface.owner.pk
    # A caller who could set this would publish their own review past moderation.
    assert written.status == ReviewStatus.PENDING


def test_a_review_answers_without_its_author_s_address_on_the_way_out(
    surface: Surface,
) -> None:
    """The list is covered in reviews' own tests; this is the reply to the POST, which
    is built from the same serializer and is the other place the address could ride out.
    """
    author = UserFactory.create(email="private-address@example.com", first_name="")
    _delivered_order_for(author, surface.product)

    response = APIClient().post(
        f"/api/products/{surface.product.pk}/reviews/",
        {"rating": 4, "body": "Good line, poor spool."},
        headers=_auth(author),
    )

    assert "private-address@example.com" not in response.content.decode()
    assert "email" not in response.data


def test_head_on_the_public_review_list_answers_as_the_get_it_stands_in_for(
    surface: Surface,
) -> None:
    ReviewFactory.create(product=surface.product, status=ReviewStatus.PUBLISHED)
    path = f"/api/products/{surface.product.pk}/reviews/"

    assert APIClient().head(path).status_code == APIClient().get(path).status_code == 200


def test_the_order_owner_check_refuses_an_order_that_is_not_the_caller_s(
    surface: Surface,
) -> None:
    """The queryset already keeps a stranger's request from reaching an object at all,
    so this asks the class itself rather than going through the view: unexercised is
    exactly what a second line of defence looks like until the first one is changed.
    """
    permission = IsOrderOwner()
    view = APIView()

    def asked_by(user: User) -> bool:
        request = Request(APIRequestFactory().get("/"))
        request.user = user
        return permission.has_object_permission(request, view, surface.order)

    assert asked_by(surface.owner)
    assert not asked_by(surface.stranger)


@pytest.mark.parametrize(
    "path", ["/api/users/register/", "/api/users/login/", "/api/users/refresh/"]
)
def test_the_token_endpoints_ask_for_no_token_of_their_own(path: str) -> None:
    """They cannot: a caller with nothing to present is the only caller they exist for.
    The project default would close them, and each of them overrides it -- simplejwt's
    three views with an empty permission tuple of their own, registration with AllowAny.
    An empty body is refused as 400, which is the answer that proves the door opened.
    """
    response = APIClient().post(path, {})

    assert response.status_code == 400


def _api_views() -> Iterator[tuple[str, type[APIView]]]:
    def walk(patterns: list[Any], prefix: str) -> Iterator[tuple[str, type[APIView]]]:
        for entry in patterns:
            route = prefix + str(entry.pattern)
            if isinstance(entry, URLResolver):
                yield from walk(entry.url_patterns, route)
            elif isinstance(entry, URLPattern) and route.startswith("api/"):
                view_class = getattr(entry.callback, "cls", None)
                if view_class is not None:
                    yield route, view_class

    yield from walk(get_resolver().url_patterns, "")


def test_every_api_view_declares_the_permissions_it_wants() -> None:
    """A view that declares nothing inherits REST_FRAMEWORK's default, which is closed,
    so forgetting is safe -- but only until somebody loosens the default for one
    resource and silently opens every quiet one along with it. Declaring is what makes
    that edit visible, and this is what keeps the next resource declaring.

    Identity, not equality: APIView reads the setting once, at class definition, so a
    view that assigned nothing of its own is still holding APIView's own list object,
    and a view that assigned the very same classes by hand is holding a different one.
    """
    inherited = [
        route
        for route, view_class in _api_views()
        if view_class.permission_classes is APIView.permission_classes
    ]

    assert inherited == []
