"""GET/POST/PATCH/DELETE /api/cart/ and DELETE /api/cart/items/<sku>/: task 5.2's cart resource.

Every operation calls straight into cart.services -- see cart.api.views' module
docstring -- so what belongs here is what is specific to the API surface: that the
resource requires authentication (there is no session for an API client to carry an
anonymous cart's token in, ADR 0002), that it is always the caller's own cart and never
one named by an id, that money in the response is a JSON string, that nothing internal
-- the cart's token among it -- appears in the body, that DELETE on /api/cart/ clears
the whole cart while DELETE on /api/cart/items/<sku>/ takes out one line, and that a
stock refusal answers with a stable code and the figure it refused against rather than a
sentence.
"""

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from catalog.models import ProductVariant
from catalog.tests.factories import ProductVariantFactory
from inventory.models import MovementKind
from inventory.services import record_movement
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

CART_URL = "/api/cart/"


def _auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {AccessToken.for_user(user)}"}


def _stocked_variant(on_hand: int = 5) -> ProductVariant:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, on_hand)
    return variant


@pytest.mark.parametrize("method", ["get", "post", "patch", "delete"])
def test_every_verb_refuses_an_unauthenticated_caller(method: str) -> None:
    response = getattr(APIClient(), method)(CART_URL, {})

    assert response.status_code == 401


def test_a_new_customer_has_an_empty_cart() -> None:
    customer = UserFactory.create()

    response = APIClient().get(CART_URL, headers=_auth(customer))

    assert response.status_code == 200
    assert response.data == {"lines": [], "total": "0.00", "item_count": 0}


def test_adding_an_item_returns_the_updated_cart() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()

    response = APIClient().post(
        CART_URL, {"sku": variant.sku, "quantity": 2}, headers=_auth(customer)
    )

    assert response.status_code == 200
    assert response.data["item_count"] == 2
    line = response.data["lines"][0]
    assert line["sku"] == variant.sku
    assert line["quantity"] == 2


def test_adding_the_same_variant_twice_sums_the_quantity() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()
    auth = _auth(customer)
    APIClient().post(CART_URL, {"sku": variant.sku, "quantity": 1}, headers=auth)

    response = APIClient().post(CART_URL, {"sku": variant.sku, "quantity": 1}, headers=auth)

    assert response.data["lines"][0]["quantity"] == 2


def test_money_in_the_cart_response_is_a_json_string() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()
    variant.price = "1234.56"
    variant.save(update_fields=["price"])

    response = APIClient().post(
        CART_URL, {"sku": variant.sku, "quantity": 1}, headers=_auth(customer)
    )

    line = response.data["lines"][0]
    assert isinstance(line["unit_price"], str)
    assert line["unit_price"] == "1234.56"
    assert isinstance(line["line_total"], str)
    assert isinstance(response.data["total"], str)
    assert response.data["total"] == "1234.56"


def test_asking_for_more_than_the_shelf_holds_is_refused() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant(on_hand=2)

    response = APIClient().post(
        CART_URL, {"sku": variant.sku, "quantity": 3}, headers=_auth(customer)
    )

    assert response.status_code == 409
    assert response.data["code"] == "insufficient_stock"
    assert response.data["available"] == 2


def test_patch_sets_an_exact_quantity() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()
    auth = _auth(customer)
    APIClient().post(CART_URL, {"sku": variant.sku, "quantity": 1}, headers=auth)

    response = APIClient().patch(CART_URL, {"sku": variant.sku, "quantity": 4}, headers=auth)

    assert response.status_code == 200
    assert response.data["lines"][0]["quantity"] == 4


def test_patch_beyond_the_shelf_is_refused() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant(on_hand=2)
    auth = _auth(customer)
    APIClient().post(CART_URL, {"sku": variant.sku, "quantity": 1}, headers=auth)

    response = APIClient().patch(CART_URL, {"sku": variant.sku, "quantity": 5}, headers=auth)

    assert response.status_code == 409
    still_one = APIClient().get(CART_URL, headers=auth)
    assert still_one.data["lines"][0]["quantity"] == 1


def test_patch_before_the_cart_exists_answers_404() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()

    response = APIClient().patch(
        CART_URL, {"sku": variant.sku, "quantity": 1}, headers=_auth(customer)
    )

    assert response.status_code == 404
    assert response.data["code"] == "cart_empty"


def test_delete_on_the_cart_clears_it_entirely() -> None:
    customer = UserFactory.create()
    first = _stocked_variant()
    second = _stocked_variant()
    auth = _auth(customer)
    APIClient().post(CART_URL, {"sku": first.sku, "quantity": 1}, headers=auth)
    APIClient().post(CART_URL, {"sku": second.sku, "quantity": 1}, headers=auth)

    response = APIClient().delete(CART_URL, headers=auth)

    assert response.status_code == 200
    assert response.data["lines"] == []


def test_delete_on_an_item_removes_only_that_line() -> None:
    customer = UserFactory.create()
    kept = _stocked_variant()
    removed = _stocked_variant()
    auth = _auth(customer)
    APIClient().post(CART_URL, {"sku": kept.sku, "quantity": 1}, headers=auth)
    APIClient().post(CART_URL, {"sku": removed.sku, "quantity": 1}, headers=auth)

    response = APIClient().delete(f"{CART_URL}items/{removed.sku}/", headers=auth)

    assert response.status_code == 200
    skus = [line["sku"] for line in response.data["lines"]]
    assert skus == [kept.sku]


def test_delete_on_an_item_needs_no_body() -> None:
    """The reason the line moved off /api/cart/ in the first place: a DELETE body is
    not something every proxy or client is guaranteed to forward."""
    customer = UserFactory.create()
    variant = _stocked_variant()
    auth = _auth(customer)
    APIClient().post(CART_URL, {"sku": variant.sku, "quantity": 1}, headers=auth)

    response = APIClient().delete(f"{CART_URL}items/{variant.sku}/", data=None, headers=auth)

    assert response.status_code == 200
    assert response.data["lines"] == []


def test_delete_on_an_item_before_the_cart_exists_answers_404() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()

    response = APIClient().delete(f"{CART_URL}items/{variant.sku}/", headers=_auth(customer))

    assert response.status_code == 404
    assert response.data["code"] == "cart_empty"


def test_delete_on_an_unknown_sku_answers_404() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()
    auth = _auth(customer)
    APIClient().post(CART_URL, {"sku": variant.sku, "quantity": 1}, headers=auth)

    response = APIClient().delete(f"{CART_URL}items/NO-SUCH-SKU/", headers=auth)

    assert response.status_code == 404


def test_the_cart_is_always_the_caller_s_own() -> None:
    owner = UserFactory.create()
    stranger = UserFactory.create()
    variant = _stocked_variant()
    APIClient().post(CART_URL, {"sku": variant.sku, "quantity": 1}, headers=_auth(owner))

    response = APIClient().get(CART_URL, headers=_auth(stranger))

    assert response.data["lines"] == []


def test_no_internal_field_appears_in_the_cart_response() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()

    response = APIClient().post(
        CART_URL, {"sku": variant.sku, "quantity": 1}, headers=_auth(customer)
    )

    body = response.content.decode()
    assert "token" not in body
    assert '"id"' not in body
