"""The published OpenAPI schema covers what task 5.4 asks it to, and nothing less.

Sibling of core.tests.test_api_permissions: that file sweeps who may call every
address, this one sweeps that every address is documented at all -- the guard that
matters here is the one that stops a resource added later from silently going
unlisted, the way the cart went unlisted before this task.
"""

import re
from collections.abc import Iterator

import pytest
from django.urls import URLPattern, URLResolver, get_resolver
from drf_spectacular.drainage import GENERATOR_STATS, reset_generator_stats
from drf_spectacular.generators import SchemaGenerator
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from orders.models import OrderStatus
from orders.tests.factories import OrderFactory
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

# The same rename drf_spectacular.plumbing applies to every path parameter named "pk"
# when api_settings.SCHEMA_COERCE_PATH_PK is on (the REST_FRAMEWORK default, left
# untouched here): "id" reads better in a client's generated code than the lookup
# field Django's router happens to use internally.
_PK_COERCION = {"pk": "id"}


def _api_routes() -> Iterator[str]:
    """Every Django route mounted under api/, walked the way test_api_permissions.py's
    _api_views() walks it -- this one keeps only the address, not the view class.
    """

    def walk(patterns: list[URLResolver | URLPattern], prefix: str) -> Iterator[str]:
        for entry in patterns:
            route = prefix + str(entry.pattern)
            if isinstance(entry, URLResolver):
                yield from walk(entry.url_patterns, route)
            elif isinstance(entry, URLPattern) and route.startswith("api/"):
                yield route

    yield from walk(get_resolver().url_patterns, "")


def _as_openapi_path(route: str) -> str:
    """Django's <converter:name> the way drf_spectacular's own path building spells it."""

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        return "{" + _PK_COERCION.get(name, name) + "}"

    return "/" + re.sub(r"<(?:[^:>]+:)?(\w+)>", replace, route)


def test_schema_generates_with_no_warnings_or_errors() -> None:
    """The cart went undocumented for a full stage of this project without a single
    test failing over it -- this asserts on the generator's own collected warnings
    rather than a substring of stdout, so the next silent one does not get the chance.
    """
    reset_generator_stats()

    # drf_spectacular ships no type information for SchemaGenerator itself.
    SchemaGenerator().get_schema(request=None, public=True)  # type: ignore[no-untyped-call]

    # No public accessor exists for these: emit_summary() only prints them, and the
    # management command's own "Warnings: 0" line is the substring this test is not
    # allowed to trust.
    assert dict(GENERATOR_STATS._warn_cache) == {}
    assert dict(GENERATOR_STATS._error_cache) == {}


def test_every_api_url_appears_as_a_path_in_the_generated_schema() -> None:
    """A resource mounted under api/ and missing from here is a resource a client
    reading the docs does not know exists -- exactly what happened to the cart.
    """
    # drf_spectacular ships no type information for SchemaGenerator itself.
    schema = SchemaGenerator().get_schema(request=None, public=True)  # type: ignore[no-untyped-call]
    schema_paths = set(schema["paths"])

    # The schema document and the UI that renders it are the documentation mechanism,
    # not a resource it documents -- neither lists itself as one of its own paths.
    routes = [route for route in _api_routes() if route not in {"api/schema/", "api/docs/"}]
    assert routes, "the urlconf walk found no api/ routes -- it is no longer walking anything"
    for route in routes:
        assert _as_openapi_path(route) in schema_paths


@pytest.mark.parametrize("path", ["/api/schema/", "/api/docs/"])
def test_the_schema_and_its_documentation_answer_an_anonymous_caller(path: str) -> None:
    """techtask 3.8 asks for reachable API documentation, and a schema is a contract,
    not a secret: neither address goes behind authentication.
    """
    response = APIClient().get(path)

    assert response.status_code == 200


def test_every_documented_429_promises_the_shared_error_shape() -> None:
    """The schema published a 429 on the sign-in a whole stage before anything returned
    one. Now that a throttle and an axes lockout both do, what the document promises has
    to be what core.api.exceptions and core.ratelimit actually build -- a `code` and a
    `detail`, the same body as every other refusal here.
    """
    # drf_spectacular ships no type information for SchemaGenerator itself.
    schema = SchemaGenerator().get_schema(request=None, public=True)  # type: ignore[no-untyped-call]

    refusals = [
        (path, method, operation["responses"]["429"])
        for path, operations in schema["paths"].items()
        for method, operation in operations.items()
        if "429" in operation["responses"]
    ]

    assert refusals, "nothing documents a 429 any more -- the endpoints that answer one still do"
    for path, method, refusal in refusals:
        shape = refusal["content"]["application/json"]["schema"]
        assert shape == {"$ref": "#/components/schemas/ErrorResponse"}, f"{method.upper()} {path}"


def test_options_on_an_order_detail_lists_no_body_fields_for_put() -> None:
    """PUT, PATCH and DELETE on an order all mean cancel_unpaid_order and read no
    body (orders.api.views' own docstring) -- orders.api.metadata.OrderMetadata is
    what keeps SimpleMetadata from describing OrderDetailSerializer's fields as PUT's
    input, which is what get_serializer_class() would otherwise hand it for want of
    a "create" or "list" action to distinguish OPTIONS by.
    """
    owner = UserFactory.create()
    order = OrderFactory.create(customer=owner, status=OrderStatus.PENDING)

    response = APIClient().options(
        f"/api/orders/{order.number}/",
        headers={"Authorization": f"Bearer {AccessToken.for_user(owner)}"},
    )

    assert response.status_code == 200
    assert "actions" not in response.data
