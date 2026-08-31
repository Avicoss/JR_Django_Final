import re
from datetime import timedelta
from decimal import Decimal

import pytest
from django.conf import settings
from django.core.cache import cache
from django.shortcuts import resolve_url
from django.template.defaultfilters import floatformat
from django.test import Client
from django.utils import timezone
from django.utils.translation import override
from pytest_django.fixtures import DjangoAssertNumQueries, Settings

from cart.models import Cart, CartItem
from catalog.models import ProductVariant
from core.ratelimit import TOO_MANY_REQUESTS
from orders.models import Order
from orders.tests.factories import OrderFactory
from orders.tests.test_checkout import a_variant
from promotions.models import DiscountRedemption
from promotions.tests.factories import DiscountCodeFactory, DiscountRedemptionFactory
from shipping.services import SELF_PICKUP
from users.models import User
from users.tests.factories import AddressFactory, UserFactory

pytestmark = pytest.mark.django_db

CHECKOUT_URL = "/en/checkout/"
TOTALS_URL = "/en/checkout/totals/"
# The address the release before this one posts to, kept as an alias (orders.urls).
OLD_TOTALS_URL = "/en/checkout/shipping-cost/"
ADD_URL = "/en/cart/add/"

# Low enough to spend in a loop, and the rate this test runs under rather than the one
# settings ship: the deployed number is a policy, not a property of the endpoint.
TOTALS_RATE = "5/min"

HIDDEN_KEY = re.compile(r'name="idempotency_key"[^>]*value="([^"]+)"')

FILLED_IN = {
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
    # Free and address-independent, so a test that is not about shipping gets
    # the same total it had before shipping existed.
    "shipping_method": SELF_PICKUP,
}


def _login_url() -> str:
    """The path login_required actually redirects an anonymous visitor to, under the
    language CHECKOUT_URL is written in. resolve_url() is the same call login_required
    itself makes on settings.LOGIN_URL, so this is a check against the real behaviour
    rather than a string that happens to match it.
    """
    with override("en"):
        return resolve_url(settings.LOGIN_URL)


def a_signed_in_customer(*lines: tuple[ProductVariant, int]) -> tuple[Client, User]:
    customer = UserFactory.create()
    client = Client()
    client.force_login(customer)
    for variant, quantity in lines:
        client.post(ADD_URL, {"sku": variant.sku, "quantity": quantity})
    return client, customer


def key_on_the_page(client: Client) -> str:
    page = client.get(CHECKOUT_URL).content.decode()
    found = HIDDEN_KEY.search(page)
    assert found is not None, "the checkout page rendered no idempotency key"
    return found.group(1)


def test_a_visitor_who_is_not_signed_in_is_sent_to_the_login_page(client: Client) -> None:
    response = client.get(CHECKOUT_URL)

    assert response.status_code == 302
    assert response.headers["Location"].startswith(_login_url())
    # And back here afterwards, rather than to the front page.
    assert CHECKOUT_URL in response.headers["Location"]


def test_a_post_from_somebody_not_signed_in_places_nothing(client: Client) -> None:
    a_variant()

    response = client.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": "anything"})

    assert response.status_code == 302
    assert response.headers["Location"].startswith(_login_url())
    assert not Order.objects.exists()


def test_opening_the_checkout_page_places_nothing() -> None:
    client, _ = a_signed_in_customer((a_variant(), 1))

    response = client.get(CHECKOUT_URL)

    assert response.status_code == 200
    assert not Order.objects.exists()
    assert CartItem.objects.count() == 1


def test_the_checkout_cannot_be_reached_with_any_other_method() -> None:
    client, _ = a_signed_in_customer((a_variant(), 1))

    assert client.put(CHECKOUT_URL).status_code == 405
    assert client.delete(CHECKOUT_URL).status_code == 405
    assert not Order.objects.exists()


def test_a_post_without_a_csrf_token_is_refused() -> None:
    variant = a_variant()
    customer = UserFactory.create()
    strict_client = Client(enforce_csrf_checks=True)
    strict_client.force_login(customer)
    strict_client.post(ADD_URL, {"sku": variant.sku, "quantity": 1})

    response = strict_client.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": "anything"})

    assert response.status_code == 403
    assert not Order.objects.exists()


def test_an_empty_cart_offers_no_form_to_submit() -> None:
    client, _ = a_signed_in_customer()

    page = client.get(CHECKOUT_URL).content.decode()

    assert "There is nothing to order" in page
    assert "Place the order" not in page


def test_checking_out_an_empty_cart_says_so_rather_than_placing_an_order() -> None:
    client, _ = a_signed_in_customer()

    response = client.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": "some-key"})

    assert response.status_code == 200
    assert "nothing to order" in response.content.decode()
    assert not Order.objects.exists()


def test_the_form_arrives_filled_in_from_the_account_and_its_default_address() -> None:
    client, customer = a_signed_in_customer((a_variant(), 1))
    AddressFactory.create(
        user=customer, is_default=True, city="Lviv", street="Svobody", postal_code="79000"
    )

    page = client.get(CHECKOUT_URL).content.decode()

    assert f'value="{customer.email}"' in page
    assert 'value="Lviv"' in page
    assert 'value="Svobody"' in page
    assert 'value="79000"' in page


def test_a_form_with_a_field_missing_comes_back_with_the_error_on_that_field() -> None:
    client, _ = a_signed_in_customer((a_variant(), 1))
    incomplete = FILLED_IN | {"idempotency_key": key_on_the_page(client), "city": ""}

    response = client.post(CHECKOUT_URL, incomplete)
    page = response.content.decode()

    assert response.status_code == 200
    assert not Order.objects.exists()
    # Django ties the message to the control it belongs to; both halves have to be here
    # or the error is a sentence floating next to ten identical boxes.
    assert 'id="id_city"' in page
    assert 'aria-invalid="true"' in page
    assert "This field is required." in page


def test_a_finished_checkout_lands_on_the_order_page() -> None:
    variant = a_variant(on_hand=5)
    client, customer = a_signed_in_customer((variant, 2))

    response = client.post(
        CHECKOUT_URL, FILLED_IN | {"idempotency_key": key_on_the_page(client)}, follow=True
    )
    page = response.content.decode()
    order = Order.objects.get()

    assert response.redirect_chain == [(f"/en/orders/{order.number}/", 302)]
    assert order.number in page
    assert order.customer == customer
    assert variant.product.name in page
    assert f"{floatformat(order.total_price, '0g')}&nbsp;&#8372;" in page
    assert "Awaiting payment" in page
    assert not CartItem.objects.exists()
    assert Cart.objects.count() == 1


def test_the_same_page_submitted_twice_places_one_order() -> None:
    """The double click, as the browser actually does it: one page, two posts."""
    variant = a_variant(on_hand=10)
    client, _ = a_signed_in_customer((variant, 2))
    submitted = FILLED_IN | {"idempotency_key": key_on_the_page(client)}

    first = client.post(CHECKOUT_URL, submitted)
    second = client.post(CHECKOUT_URL, submitted)

    assert first.headers["Location"] == second.headers["Location"]
    assert Order.objects.count() == 1
    assert Order.objects.get().items.count() == 1


def test_two_pages_open_at_once_carry_two_different_keys() -> None:
    client, _ = a_signed_in_customer((a_variant(), 1))

    assert key_on_the_page(client) != key_on_the_page(client)


def test_a_line_the_warehouse_cannot_cover_names_the_product_and_what_is_left() -> None:
    variant = a_variant(on_hand=5)
    client, customer = a_signed_in_customer((variant, 3))
    # Sold to somebody else while this customer was filling in the form.
    other_client, _ = a_signed_in_customer((variant, 3))
    other_client.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": key_on_the_page(other_client)})

    response = client.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": key_on_the_page(client)})
    page = response.content.decode()

    assert response.status_code == 200
    assert Order.objects.filter(customer=customer).count() == 0
    assert variant.product.name in page
    assert "Only 2 of" in page
    assert CartItem.objects.filter(cart__customer=customer).count() == 1


def test_a_withdrawn_variant_stops_the_checkout_and_names_the_line() -> None:
    variant = a_variant(on_hand=5)
    client, _ = a_signed_in_customer((variant, 1))
    key = key_on_the_page(client)
    variant.is_active = False
    variant.save(update_fields=["is_active"])

    page = client.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": key}).content.decode()

    assert not Order.objects.exists()
    assert "is no longer sold" in page
    assert variant.product.name in page


def test_an_order_belongs_to_one_account_and_nobody_else_can_open_it() -> None:
    client, _ = a_signed_in_customer((a_variant(on_hand=5), 1))
    client.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": key_on_the_page(client)})
    order = Order.objects.get()

    somebody_else, _ = a_signed_in_customer()

    assert somebody_else.get(f"/en/orders/{order.number}/").status_code == 404
    # An order that never existed answers identically, so the number tells nobody
    # whether it is real.
    assert somebody_else.get("/en/orders/ZZZZZ-99999/").status_code == 404


def test_the_order_page_is_for_signed_in_customers_only(client: Client) -> None:
    owner, _ = a_signed_in_customer((a_variant(on_hand=5), 1))
    owner.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": key_on_the_page(owner)})
    order = Order.objects.get()

    response = client.get(f"/en/orders/{order.number}/")

    assert response.status_code == 302
    assert response.headers["Location"].startswith(_login_url())


def test_the_checkout_page_reads_its_lines_in_a_fixed_number_of_queries(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    """A cart of four lines costs what a cart of one costs.

    Pinned so that a template reaching through a relation per line shows up here rather
    than in a slow page nobody measured.
    """
    lines = [(a_variant(), 1) for _ in range(4)]
    client, customer = a_signed_in_customer(*lines)
    AddressFactory.create(user=customer)

    with django_assert_num_queries(7):
        client.get(CHECKOUT_URL)


def test_the_order_page_reads_its_lines_in_a_fixed_number_of_queries(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    lines = [(a_variant(on_hand=5), 1) for _ in range(4)]
    client, _ = a_signed_in_customer(*lines)
    client.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": key_on_the_page(client)})
    order = Order.objects.get()

    with django_assert_num_queries(7):
        client.get(f"/en/orders/{order.number}/")


def test_the_cart_page_offers_the_way_to_the_checkout() -> None:
    client, _ = a_signed_in_customer((a_variant(), 1))

    assert 'href="/en/checkout/"' in client.get("/en/cart/").content.decode()


def test_the_order_page_prints_its_own_copy_of_the_catalogue() -> None:
    variant = a_variant(on_hand=5)
    client, _ = a_signed_in_customer((variant, 1))
    client.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": key_on_the_page(client)})
    order = Order.objects.get()
    name_when_bought = variant.product.name

    variant.product.name = "Renamed after the sale"
    variant.product.save(update_fields=["name"])
    variant.price = Decimal("1.00")
    variant.is_active = False
    variant.save(update_fields=["price", "is_active"])

    page = client.get(f"/en/orders/{order.number}/").content.decode()

    assert name_when_bought in page
    assert "Renamed after the sale" not in page


def test_a_key_that_placed_somebody_elses_order_is_refused_rather_than_answered() -> None:
    """A guessed key must not open another account's order page, or say that it exists."""
    owner, _ = a_signed_in_customer((a_variant(on_hand=5), 1))
    stolen_key = key_on_the_page(owner)
    owner.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": stolen_key})
    somebody_else, other_customer = a_signed_in_customer((a_variant(on_hand=5), 1))

    response = somebody_else.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": stolen_key})
    page = response.content.decode()

    assert response.status_code == 200
    assert "This checkout form has expired" in page
    assert Order.objects.get().number not in page
    assert not Order.objects.filter(customer=other_customer).exists()


def test_a_line_that_sold_out_entirely_says_so() -> None:
    variant = a_variant(on_hand=2)
    client, customer = a_signed_in_customer((variant, 2))
    faster, _ = a_signed_in_customer((variant, 2))
    faster.post(CHECKOUT_URL, FILLED_IN | {"idempotency_key": key_on_the_page(faster)})

    page = client.post(
        CHECKOUT_URL, FILLED_IN | {"idempotency_key": key_on_the_page(client)}
    ).content.decode()

    assert "has just sold out" in page
    assert variant.product.name in page
    assert not Order.objects.filter(customer=customer).exists()


def test_the_checkout_page_offers_somewhere_to_type_a_discount_code() -> None:
    client, _customer = a_signed_in_customer((a_variant(), 1))

    page = client.get(CHECKOUT_URL).content.decode()

    assert 'name="discount_code"' in page
    assert TOTALS_URL in page


def test_a_valid_code_shows_the_discount_and_the_total_it_leaves() -> None:
    client, _customer = a_signed_in_customer((_priced_variant("1000.00"), 1))
    DiscountCodeFactory.create(code="SPRING10", percent_off=Decimal("10.00"))

    with override("en"):
        summary = client.post(
            TOTALS_URL, FILLED_IN | {"discount_code": "spring10"}
        ).content.decode()

    assert "Discount" in summary
    assert floatformat(Decimal("100.00"), "0g") in summary
    assert floatformat(Decimal("900.00"), "0g") in summary


@pytest.mark.parametrize(
    ("campaign", "expected"),
    [
        ({}, "We do not recognise that discount code."),
        ({"code": "NOTYET", "valid_from": None}, "cannot be used yet"),
        ({"code": "GONE", "valid_until": None}, "has expired"),
        ({"code": "SPENT", "usage_limit": 1}, "has been fully used"),
        ({"code": "TOOSMALL", "minimum_order_value": Decimal("5000.00")}, "applies to orders from"),
    ],
)
def test_each_way_a_code_can_fail_says_which_one_it_was(
    campaign: dict[str, object], expected: str
) -> None:
    """One sentence per reason. A single "this code cannot be used" would be true of all
    of them and would leave the customer with nothing to do about any of them.
    """
    client, _customer = a_signed_in_customer((a_variant(), 1))
    typed = _a_campaign(campaign)

    with override("en"):
        summary = client.post(TOTALS_URL, FILLED_IN | {"discount_code": typed}).content.decode()

    assert expected in summary


def test_a_code_this_customer_has_already_used_says_so() -> None:
    client, customer = a_signed_in_customer((a_variant(), 1))
    code = DiscountCodeFactory.create(code="ONEEACH", per_customer_limit=1)
    DiscountRedemptionFactory.create(
        discount_code=code, customer=customer, order=OrderFactory.create(customer=customer)
    )

    with override("en"):
        summary = client.post(TOTALS_URL, FILLED_IN | {"discount_code": "ONEEACH"}).content.decode()

    assert "already used that discount code" in summary


def test_a_refused_code_leaves_the_delivery_and_the_total_alone() -> None:
    """A code that cannot be applied is not a broken page. The customer keeps what they
    typed, the order still adds up without the discount, and the reason sits beside it.
    """
    client, _customer = a_signed_in_customer((_priced_variant("1000.00"), 1))

    with override("en"):
        summary = client.post(
            TOTALS_URL, FILLED_IN | {"discount_code": "NOTACODE"}
        ).content.decode()

    assert "We do not recognise" in summary
    assert floatformat(Decimal("1000.00"), "0g") in summary


def test_a_code_that_stopped_being_valid_between_the_page_and_the_button_is_refused() -> None:
    """The preview is not a promise, and this is the moment that says so. The page showed
    a discount; by the time the form was posted the campaign was spent out, and what
    decides is claim_discount under the row lock, not the figure the browser was holding.
    """
    client, customer = a_signed_in_customer((_priced_variant("1000.00"), 1))
    code = DiscountCodeFactory.create(code="LASTONE", usage_limit=1)
    with override("en"):
        preview = client.post(TOTALS_URL, FILLED_IN | {"discount_code": "LASTONE"}).content.decode()
    assert "Discount" in preview

    DiscountRedemptionFactory.create(discount_code=code)
    with override("en"):
        answer = client.post(
            CHECKOUT_URL,
            FILLED_IN | {"idempotency_key": key_on_the_page(client), "discount_code": "LASTONE"},
        )

    assert answer.status_code == 200
    assert "fully used" in answer.content.decode()
    assert not Order.objects.filter(customer=customer).exists()


def test_a_checkout_that_carries_a_code_stores_the_discount_on_the_order() -> None:
    client, customer = a_signed_in_customer((_priced_variant("1000.00"), 1))
    DiscountCodeFactory.create(code="SPRING10", percent_off=Decimal("10.00"))

    client.post(
        CHECKOUT_URL,
        FILLED_IN | {"idempotency_key": key_on_the_page(client), "discount_code": "SPRING10"},
    )

    order = Order.objects.get(customer=customer)
    assert order.discount_amount == Decimal("100.00")
    assert order.total_price == Decimal("900.00")
    assert DiscountRedemption.objects.filter(order=order).exists()


def test_the_order_page_prints_the_discount_it_was_given() -> None:
    client, customer = a_signed_in_customer((_priced_variant("1000.00"), 1))
    DiscountCodeFactory.create(code="SPRING10", percent_off=Decimal("10.00"))
    client.post(
        CHECKOUT_URL,
        FILLED_IN | {"idempotency_key": key_on_the_page(client), "discount_code": "SPRING10"},
    )
    order = Order.objects.get(customer=customer)

    with override("en"):
        page = client.get(f"/en/orders/{order.number}/").content.decode()

    assert "Discount" in page
    assert floatformat(Decimal("100.00"), "0g") in page


def test_a_code_worth_more_than_the_cart_says_so_instead_of_a_server_error() -> None:
    """order_total_price_not_negative would refuse the order this code would produce.
    What the customer gets is a sentence, and the constraint stays the backstop it was.
    """
    client, customer = a_signed_in_customer((_priced_variant("100.00"), 1))
    DiscountCodeFactory.create(code="TOOBIG", percent_off=None, amount_off=Decimal("5000.00"))

    with override("en"):
        answer = client.post(
            CHECKOUT_URL,
            FILLED_IN | {"idempotency_key": key_on_the_page(client), "discount_code": "TOOBIG"},
        )

    assert answer.status_code == 200
    assert "worth more than the items in your cart" in answer.content.decode()
    assert not Order.objects.filter(customer=customer).exists()


def test_the_totals_endpoint_is_rate_limited(settings: Settings) -> None:
    """Pricing a code is also an answer to "does this code exist", and a caller who can
    ask that as fast as they like can walk a code space. The limit bounds that; it does
    not close it, and core.ratelimit says why it cannot be closed.
    """
    client, _customer = a_signed_in_customer((a_variant(), 1))
    # The throttle counts through the process-wide cache, which earlier tests in this
    # module have already spent requests against. The test settings leave every scope
    # without a rate, the way they switch axes off, so this supplies its own.
    cache.clear()
    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "DEFAULT_THROTTLE_RATES": {"checkout-totals": TOTALS_RATE},
    }
    limit = int(TOTALS_RATE.split("/")[0])
    for _ in range(limit):
        assert client.post(TOTALS_URL, FILLED_IN).status_code == 200

    assert client.post(TOTALS_URL, FILLED_IN).status_code == TOO_MANY_REQUESTS


def test_the_address_the_previous_release_posts_to_still_answers() -> None:
    """A checkout page rendered before this release keeps posting to the old path for as
    long as that tab is open, and a 404 there would stop its summary updating while the
    page still looked right (ADR 0017, the paragraph about addresses). Same view, same
    figures.
    """
    client, _customer = a_signed_in_customer((_priced_variant("1000.00"), 1))
    DiscountCodeFactory.create(code="SPRING10", percent_off=Decimal("10.00"))
    body = FILLED_IN | {"discount_code": "SPRING10"}

    with override("en"):
        old_path = client.post(OLD_TOTALS_URL, body)
        new_path = client.post(TOTALS_URL, body)

    assert old_path.status_code == 200
    assert old_path.content == new_path.content
    assert floatformat(Decimal("100.00"), "0g") in old_path.content.decode()


def _priced_variant(price: str) -> ProductVariant:
    variant = a_variant()
    variant.price = Decimal(price)
    variant.save(update_fields=["price"])
    return variant


def _a_campaign(campaign: dict[str, object]) -> str:
    """One of the parametrised campaigns above, created, and the code to type for it.

    An empty dict means no campaign at all, which is how the unknown-code row asks for a
    code the shop has never issued. A None for one end of the window means "put that end
    where the campaign is not open now"; a usage_limit of one means "and spend it".
    """
    if not campaign:
        return "NOTACODE"
    attributes = dict(campaign)
    now = timezone.now()
    if attributes.get("valid_from", "unset") is None:
        attributes["valid_from"] = now + timedelta(days=1)
        attributes["valid_until"] = now + timedelta(days=2)
    if attributes.get("valid_until", "unset") is None:
        attributes["valid_from"] = now - timedelta(days=2)
        attributes["valid_until"] = now - timedelta(days=1)
    spend_it = attributes.get("usage_limit") == 1
    code = DiscountCodeFactory.create(**attributes)
    if spend_it:
        DiscountRedemptionFactory.create(discount_code=code)
    return str(code.code)
