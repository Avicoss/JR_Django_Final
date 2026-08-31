"""POST /api/orders/, GET (list and detail) and PATCH/PUT/DELETE: task 5.2's order resource.

Creation calls orders.services.place_order, and every one of PATCH, PUT and DELETE
calls orders.services.cancel_unpaid_order -- see orders.api.views' module docstring for
why all three answer with the one transition a customer may ask for. What belongs here
is what is specific to the API: that an order placed through this endpoint reserved
stock and emptied the cart exactly the way a storefront checkout does (task 5.2's
acceptance criterion 2), that money in the response is a JSON string, that the
Idempotency-Key header is what protects a retried POST, that nothing internal leaks
into a response, and that one customer never reaches another's order by number.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from cart.models import Cart, CartItem
from cart.services import add_to_cart, get_or_create_cart
from catalog.models import ProductVariant
from catalog.tests.factories import ProductVariantFactory
from inventory.models import MovementKind, StockItem
from inventory.services import record_movement
from orders.models import Order, OrderStatus
from orders.tests.factories import OrderFactory
from promotions.models import DiscountRedemption
from promotions.tests.factories import DiscountCodeFactory, DiscountRedemptionFactory
from shipping.services import SELF_PICKUP
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

ORDERS_URL = "/api/orders/"

# Free and address-independent (see orders/tests/test_checkout.py's own note), so a
# test that is not about shipping at all does not also have to reason about a courier
# reaching the address it made up.
SHIPPING_METHOD = SELF_PICKUP

DELIVERY_BODY = {
    "contact_email": "taras@example.com",
    "contact_phone": "+380501234567",
    "recipient_name": "Taras Bondarenko",
    "recipient_phone": "+380507654321",
    "region": "Kyivska",
    "city": "Kyiv",
    "street": "Khreshchatyk",
    "building": "22",
    "apartment": "7",
    "postal_code": "01001",
    "shipping_method": SHIPPING_METHOD,
}


def _auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {AccessToken.for_user(user)}"}


def _idempotency(key: str = "a-test-idempotency-key") -> dict[str, str]:
    return {"Idempotency-Key": key}


def _headers(user: User, key: str = "a-test-idempotency-key") -> dict[str, str]:
    return {**_auth(user), **_idempotency(key)}


def _stocked_variant(on_hand: int = 5) -> ProductVariant:
    variant = ProductVariantFactory.create()
    record_movement(variant, MovementKind.RECEIPT, on_hand)
    return variant


def _cart_with_item(customer: User, variant: ProductVariant, quantity: int = 1) -> Cart:
    cart = get_or_create_cart(customer, SessionStore())
    add_to_cart(cart, variant, quantity)
    return cart


def _reserved(variant: ProductVariant) -> int:
    stock_item = StockItem.objects.filter(variant=variant).first()
    return stock_item.quantity_reserved if stock_item is not None else 0


def test_placing_an_order_requires_authentication() -> None:
    response = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_idempotency())

    assert response.status_code == 401


def test_placing_an_order_without_the_idempotency_key_header_is_refused() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()
    _cart_with_item(customer, variant)

    response = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_auth(customer))

    assert response.status_code == 400
    assert response.data["code"] == "idempotency_key_required"
    assert not Order.objects.exists()


def test_an_order_placed_through_the_api_reserves_stock_and_empties_the_cart() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant(on_hand=5)
    cart = _cart_with_item(customer, variant, quantity=2)

    response = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(customer))

    assert response.status_code == 201
    assert Order.objects.count() == 1
    assert _reserved(variant) == 2
    assert not CartItem.objects.filter(cart=cart).exists()
    assert response.data["number"] == Order.objects.get().number


def test_money_in_the_order_response_is_a_json_string() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()
    variant.price = "500.00"
    variant.save(update_fields=["price"])
    _cart_with_item(customer, variant, quantity=1)

    response = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(customer))

    assert isinstance(response.data["total_price"], str)
    assert isinstance(response.data["items_subtotal"], str)
    assert response.data["items"][0]["unit_price"] == "500.00"
    assert isinstance(response.data["items"][0]["unit_price"], str)


def test_no_internal_field_leaks_into_the_order_response() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()
    _cart_with_item(customer, variant)

    response = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(customer))

    body = response.content.decode()
    assert "idempotency" not in body.lower()
    assert "sent_at" not in body
    assert "cart" not in body.lower()


def test_repeating_the_same_idempotency_key_returns_the_first_order_not_a_second() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant(on_hand=5)
    _cart_with_item(customer, variant, quantity=1)
    headers = _headers(customer, key="repeat-me")

    first = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=headers)
    # Nothing is in the cart for the second attempt to place, the same way a page
    # reload after checkout finds nothing -- and the second call still answers with
    # the order the first one placed.
    second = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=headers)

    assert first.status_code == second.status_code == 201
    assert first.data["number"] == second.data["number"]
    assert Order.objects.count() == 1


def test_an_idempotency_key_already_spent_by_someone_else_is_refused() -> None:
    owner = UserFactory.create()
    stranger = UserFactory.create()
    owner_variant = _stocked_variant()
    _cart_with_item(owner, owner_variant, quantity=1)
    APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(owner, key="shared-key"))

    stranger_variant = _stocked_variant()
    _cart_with_item(stranger, stranger_variant, quantity=1)
    response = APIClient().post(
        ORDERS_URL, DELIVERY_BODY, headers=_headers(stranger, key="shared-key")
    )

    assert response.status_code == 409
    assert response.data["code"] == "idempotency_key_conflict"
    assert Order.objects.count() == 1


def test_an_empty_cart_cannot_be_ordered() -> None:
    customer = UserFactory.create()

    response = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(customer))

    assert response.status_code == 400
    assert response.data["code"] == "empty_cart"
    assert not Order.objects.exists()


def test_asking_for_more_than_the_shelf_holds_is_refused() -> None:
    """Acceptance criterion: the full response for a stock refusal, code and fields --
    a client switches on `code` and reads `variant_sku`/`requested`/`available`
    straight off the body, never by parsing `detail` in any language."""
    customer = UserFactory.create()
    variant = _stocked_variant(on_hand=1)
    _cart_with_item(customer, variant, quantity=1)
    # The cart itself was allowed to hold one; the shelf drops to nothing between
    # adding to the cart and checking out, the same race orders/tests/test_checkout.py
    # covers at the service layer.
    StockItem.objects.filter(variant=variant).update(quantity_on_hand=0)

    response = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(customer))

    assert response.status_code == 409
    assert response.data == {
        "code": "insufficient_stock",
        "detail": f"{variant.sku}: 1 requested, only 0 available",
        "variant_sku": variant.sku,
        "requested": 1,
        "available": 0,
    }
    assert not Order.objects.exists()


def test_an_unknown_shipping_method_is_refused_with_its_own_code() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()
    _cart_with_item(customer, variant, quantity=1)
    body = {**DELIVERY_BODY, "shipping_method": "no_such_method"}

    response = APIClient().post(ORDERS_URL, body, headers=_headers(customer))

    assert response.status_code == 400
    assert response.data["code"] == "unknown_shipping_method"
    assert response.data["shipping_method"] == "no_such_method"
    assert not Order.objects.exists()


def test_a_courier_address_outside_its_city_is_refused_with_its_own_code() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()
    _cart_with_item(customer, variant, quantity=1)
    body = {**DELIVERY_BODY, "shipping_method": "courier", "city": "Lviv"}

    response = APIClient().post(ORDERS_URL, body, headers=_headers(customer))

    assert response.status_code == 400
    assert response.data["code"] == "address_not_serviceable"
    assert response.data["shipping_method"] == "courier"
    assert response.data["reason"] == "outside_courier_city"
    assert not Order.objects.exists()


def test_a_variant_withdrawn_from_the_catalogue_is_refused_with_its_own_code() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant()
    _cart_with_item(customer, variant, quantity=1)
    variant.is_active = False
    variant.save(update_fields=["is_active"])

    response = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(customer))

    assert response.status_code == 400
    assert response.data["code"] == "variant_no_longer_sold"
    assert response.data["variant_sku"] == variant.sku
    assert not Order.objects.exists()


def test_the_list_holds_only_the_caller_s_own_orders() -> None:
    owner = UserFactory.create()
    stranger = UserFactory.create()
    OrderFactory.create(customer=owner)
    OrderFactory.create(customer=stranger)

    response = APIClient().get(ORDERS_URL, headers=_auth(owner))

    assert response.data["count"] == 1


def test_the_list_requires_authentication() -> None:
    response = APIClient().get(ORDERS_URL)

    assert response.status_code == 401


def test_a_customer_reads_their_own_order_by_number() -> None:
    customer = UserFactory.create()
    order = OrderFactory.create(customer=customer)

    response = APIClient().get(f"{ORDERS_URL}{order.number}/", headers=_auth(customer))

    assert response.status_code == 200
    assert response.data["number"] == order.number


def test_a_stranger_s_order_answers_404_not_403() -> None:
    owner = UserFactory.create()
    stranger = UserFactory.create()
    order = OrderFactory.create(customer=owner)

    response = APIClient().get(f"{ORDERS_URL}{order.number}/", headers=_auth(stranger))

    assert response.status_code == 404


def test_a_made_up_order_number_answers_404() -> None:
    customer = UserFactory.create()

    response = APIClient().get(f"{ORDERS_URL}NOSUCH-ORDER1/", headers=_auth(customer))

    assert response.status_code == 404


@pytest.mark.parametrize("method", ["patch", "put", "delete"])
def test_cancelling_a_pending_order_releases_its_stock(method: str) -> None:
    customer = UserFactory.create()
    variant = _stocked_variant(on_hand=5)
    _cart_with_item(customer, variant, quantity=2)
    placed = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(customer))
    assert placed.status_code == 201
    assert _reserved(variant) == 2

    response = getattr(APIClient(), method)(
        f"{ORDERS_URL}{placed.data['number']}/", headers=_auth(customer)
    )

    assert response.status_code == 200
    assert response.data["status"] == OrderStatus.CANCELLED
    assert _reserved(variant) == 0


def test_cancelling_twice_releases_stock_exactly_once() -> None:
    customer = UserFactory.create()
    variant = _stocked_variant(on_hand=5)
    _cart_with_item(customer, variant, quantity=2)
    placed = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(customer))
    number = placed.data["number"]

    first = APIClient().delete(f"{ORDERS_URL}{number}/", headers=_auth(customer))
    second = APIClient().delete(f"{ORDERS_URL}{number}/", headers=_auth(customer))

    assert first.status_code == 200
    assert second.status_code == 409
    assert _reserved(variant) == 0


def test_a_stranger_cannot_cancel_someone_else_s_order() -> None:
    owner = UserFactory.create()
    stranger = UserFactory.create()
    order = OrderFactory.create(customer=owner, status=OrderStatus.PENDING)

    response = APIClient().delete(f"{ORDERS_URL}{order.number}/", headers=_auth(stranger))

    assert response.status_code == 404
    order.refresh_from_db()
    assert order.status == OrderStatus.PENDING


def test_a_paid_order_cannot_be_cancelled_by_the_customer() -> None:
    customer = UserFactory.create()
    order = OrderFactory.create(customer=customer, status=OrderStatus.PAID)

    response = APIClient().delete(f"{ORDERS_URL}{order.number}/", headers=_auth(customer))

    assert response.status_code == 409
    assert response.data["code"] == "order_not_cancellable"
    order.refresh_from_db()
    assert order.status == OrderStatus.PAID


def test_price_precision_survives_the_json_round_trip() -> None:
    """The reason a Decimal is a string at all: 1010.10 is not exactly representable
    as a binary float, and a client parsing it back as a number would lose the cents."""
    customer = UserFactory.create()
    variant = _stocked_variant()
    variant.price = "1010.10"
    variant.save(update_fields=["price"])
    _cart_with_item(customer, variant, quantity=1)

    response = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(customer))

    assert Decimal(response.data["items"][0]["unit_price"]) == Decimal("1010.10")


def test_an_order_placed_with_a_discount_code_reports_what_came_off() -> None:
    customer = UserFactory.create()
    variant = _priced_variant("1000.00")
    _cart_with_item(customer, variant, quantity=1)
    DiscountCodeFactory.create(code="SPRING10", percent_off=Decimal("10.00"))

    response = APIClient().post(
        ORDERS_URL, {**DELIVERY_BODY, "discount_code": "SPRING10"}, headers=_headers(customer)
    )

    assert response.status_code == 201
    assert response.data["items_subtotal"] == "1000.00"
    assert response.data["discount_amount"] == "100.00"
    assert response.data["total_price"] == "900.00"
    redemption = DiscountRedemption.objects.get(order__number=response.data["number"])
    assert redemption.customer == customer


def test_an_order_without_a_discount_code_needs_no_such_field() -> None:
    """The field is optional, so a client written before this task existed still works."""
    customer = UserFactory.create()
    _cart_with_item(customer, _stocked_variant(), quantity=1)

    response = APIClient().post(ORDERS_URL, DELIVERY_BODY, headers=_headers(customer))

    assert response.status_code == 201
    assert response.data["discount_amount"] == "0.00"
    assert not DiscountRedemption.objects.exists()


def test_a_retried_post_with_a_discount_code_spends_it_once() -> None:
    """The header is what makes the POST safe to repeat, and the redemption inherits it:
    one key places one order, and one order holds at most one redemption.
    """
    customer = UserFactory.create()
    _cart_with_item(customer, _priced_variant("1000.00"), quantity=1)
    DiscountCodeFactory.create(code="ONLYONE", usage_limit=1)
    body = {**DELIVERY_BODY, "discount_code": "ONLYONE"}

    first = APIClient().post(ORDERS_URL, body, headers=_headers(customer))
    second = APIClient().post(ORDERS_URL, body, headers=_headers(customer))

    assert first.status_code == 201
    assert second.data["number"] == first.data["number"]
    assert DiscountRedemption.objects.count() == 1


@pytest.mark.parametrize(
    ("campaign", "expected_status", "expected_code"),
    [
        (None, 400, "unknown_discount_code"),
        ({"valid_from": "later"}, 400, "discount_not_yet_valid"),
        ({"valid_until": "earlier"}, 400, "discount_expired"),
        ({"usage_limit": 1, "spent": True}, 409, "discount_exhausted"),
        ({"minimum_order_value": Decimal("5000.00")}, 400, "order_below_discount_minimum"),
        ({"percent_off": None, "amount_off": Decimal("5000.00")}, 400, "discount_exceeds_order"),
    ],
)
def test_every_way_a_discount_can_be_refused_has_its_own_code(
    campaign: dict[str, object] | None, expected_status: int, expected_code: str
) -> None:
    """What a client actually switches on. Each reason is its own code, because an API
    consumer that had to tell them apart by reading an English sentence would have no
    contract at all.
    """
    customer = UserFactory.create()
    _cart_with_item(customer, _priced_variant("1000.00"), quantity=1)
    typed = _a_campaign(campaign)

    response = APIClient().post(
        ORDERS_URL, {**DELIVERY_BODY, "discount_code": typed}, headers=_headers(customer)
    )

    assert response.status_code == expected_status
    assert response.data["code"] == expected_code
    assert not Order.objects.filter(customer=customer).exists()


def test_the_refusal_for_a_cart_below_the_threshold_carries_the_threshold() -> None:
    """A string, not a float: DRF's JSON encoder turns a Decimal into a float, and this
    project does not let a float near an amount of money -- in a response any more than
    in a column.
    """
    customer = UserFactory.create()
    _cart_with_item(customer, _priced_variant("1000.00"), quantity=1)
    DiscountCodeFactory.create(code="BIGORDER", minimum_order_value=Decimal("5000.00"))

    response = APIClient().post(
        ORDERS_URL, {**DELIVERY_BODY, "discount_code": "BIGORDER"}, headers=_headers(customer)
    )

    assert response.data["minimum_order_value"] == "5000.00"


def test_the_refusal_for_a_code_this_customer_has_used_carries_the_allowance() -> None:
    customer = UserFactory.create()
    _cart_with_item(customer, _priced_variant("1000.00"), quantity=1)
    code = DiscountCodeFactory.create(code="ONEEACH", per_customer_limit=1)
    DiscountRedemptionFactory.create(
        discount_code=code, customer=customer, order=OrderFactory.create(customer=customer)
    )

    response = APIClient().post(
        ORDERS_URL, {**DELIVERY_BODY, "discount_code": "ONEEACH"}, headers=_headers(customer)
    )

    assert response.status_code == 409
    assert response.data["code"] == "discount_already_used"
    assert response.data["per_customer_limit"] == 1


def test_the_refusal_for_an_unknown_code_echoes_what_was_typed() -> None:
    customer = UserFactory.create()
    _cart_with_item(customer, _stocked_variant(), quantity=1)

    response = APIClient().post(
        ORDERS_URL, {**DELIVERY_BODY, "discount_code": "NOTACODE"}, headers=_headers(customer)
    )

    assert response.data["discount_code"] == "NOTACODE"


def test_cancelling_an_order_through_the_api_gives_its_discount_code_back() -> None:
    customer = UserFactory.create()
    _cart_with_item(customer, _priced_variant("1000.00"), quantity=1)
    DiscountCodeFactory.create(code="COMEBACK", usage_limit=1)
    client = APIClient()
    placed = client.post(
        ORDERS_URL, {**DELIVERY_BODY, "discount_code": "COMEBACK"}, headers=_headers(customer)
    )

    client.delete(f"{ORDERS_URL}{placed.data['number']}/", headers=_auth(customer))

    assert DiscountRedemption.objects.get().released_at is not None


def _priced_variant(price: str, on_hand: int = 5) -> ProductVariant:
    variant = _stocked_variant(on_hand=on_hand)
    variant.price = Decimal(price)
    variant.save(update_fields=["price"])
    return variant


def _a_campaign(campaign: dict[str, object] | None) -> str:
    """One of the parametrised campaigns above, created, and the code to type for it.

    None means the shop has never issued the code at all. "later" and "earlier" put the
    validity window where the campaign is not open now, and "spent" takes the one use it
    was given.
    """
    if campaign is None:
        return "NOTACODE"
    attributes = dict(campaign)
    spend_it = bool(attributes.pop("spent", False))
    now = timezone.now()
    if attributes.get("valid_from") == "later":
        attributes["valid_from"] = now + timedelta(days=1)
        attributes["valid_until"] = now + timedelta(days=2)
    if attributes.get("valid_until") == "earlier":
        attributes["valid_from"] = now - timedelta(days=2)
        attributes["valid_until"] = now - timedelta(days=1)
    code = DiscountCodeFactory.create(**attributes)
    if spend_it:
        DiscountRedemptionFactory.create(discount_code=code)
    return str(code.code)
