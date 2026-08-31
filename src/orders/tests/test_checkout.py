import threading
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.db import IntegrityError, connection
from django.utils.translation import override
from pytest_django.fixtures import Settings

from cart.models import Cart, CartItem
from cart.services import add_to_cart, get_or_create_cart
from catalog.models import ProductVariant
from catalog.tests.factories import ProductVariantFactory
from inventory.models import MovementKind, StockItem, StockMovement
from inventory.services import InsufficientStock, StockLine, record_movement, reserve_stock
from orders import services
from orders.models import Order, OrderItem, OrderStatus
from orders.services import (
    DeliveryDetails,
    EmptyCart,
    IdempotencyKeyRejected,
    VariantNoLongerSold,
    new_idempotency_key,
    place_order,
)
from promotions.models import DiscountCode, DiscountRedemption
from promotions.services import DiscountExceedsOrder, DiscountExhausted
from promotions.tests.factories import DiscountCodeFactory, DiscountRedemptionFactory
from shipping.ports import AddressNotServiceable, UnknownShippingMethod
from shipping.services import CARRIER_BRANCH, COURIER, SELF_PICKUP
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

# Free and address-independent, so tests that are not about shipping at all -- most of
# this file -- get the same items_subtotal-equals-total arithmetic they had before
# shipping existed. Tests of the shipping figure itself pick their own method.
SHIPPING_METHOD = SELF_PICKUP

DELIVERY = DeliveryDetails(
    contact_email="taras@example.com",
    contact_phone="+380501234567",
    recipient_name="Taras Bondarenko",
    recipient_phone="+380507654321",
    region="Kyivska",
    city="Kyiv",
    street="Khreshchatyk",
    building="22",
    apartment="7",
    postal_code="01001",
)


def a_variant(on_hand: int = 10, **kwargs: object) -> ProductVariant:
    variant = ProductVariantFactory.create(**kwargs)
    if on_hand:
        record_movement(variant, MovementKind.RECEIPT, on_hand)
    return variant


def a_cart_of(customer: User, *lines: tuple[ProductVariant, int]) -> Cart:
    # A signed-in customer's cart is keyed by the account, so the session is never read.
    cart = get_or_create_cart(customer, SessionStore())
    for variant, quantity in lines:
        add_to_cart(cart, variant, quantity)
    return cart


def reserved_of(variant: ProductVariant) -> int:
    stock_item = StockItem.objects.filter(variant=variant).first()
    return stock_item.quantity_reserved if stock_item is not None else 0


def test_a_cart_becomes_an_order_with_the_stock_reserved_and_the_lines_gone() -> None:
    customer = UserFactory.create()
    rod = a_variant(on_hand=5)
    reel = a_variant(on_hand=3)
    cart = a_cart_of(customer, (rod, 2), (reel, 1))

    order = place_order(
        cart=cart,
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=SHIPPING_METHOD,
    )

    assert order.customer == customer
    assert order.status == OrderStatus.PENDING
    assert order.items.count() == 2
    assert (reserved_of(rod), reserved_of(reel)) == (2, 1)
    # The lines are gone and the cart itself is not: what was bought is what the order
    # records now, and a customer has exactly one cart for the life of the account.
    assert not CartItem.objects.filter(cart=cart).exists()
    assert Cart.objects.filter(pk=cart.pk).exists()


def test_the_order_copies_the_address_and_the_contacts_it_was_given() -> None:
    customer = UserFactory.create()
    cart = a_cart_of(customer, (a_variant(), 1))

    order = place_order(
        cart=cart,
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=SHIPPING_METHOD,
    )

    assert order.contact_email == DELIVERY.contact_email
    assert order.contact_phone == DELIVERY.contact_phone
    assert order.recipient_name == DELIVERY.recipient_name
    assert order.recipient_phone == DELIVERY.recipient_phone
    assert (order.region, order.city, order.street) == ("Kyivska", "Kyiv", "Khreshchatyk")
    assert (order.building, order.apartment, order.postal_code) == ("22", "7", "01001")


def test_the_total_is_the_sum_of_the_lines_and_the_database_agrees() -> None:
    customer = UserFactory.create()
    rod = a_variant(on_hand=5)
    rod.price = Decimal("2450.00")
    rod.save(update_fields=["price"])
    reel = a_variant(on_hand=5)
    reel.price = Decimal("1799.50")
    reel.save(update_fields=["price"])
    cart = a_cart_of(customer, (rod, 2), (reel, 1))

    order = place_order(
        cart=cart,
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=SHIPPING_METHOD,
    )

    expected = Decimal("2450.00") * 2 + Decimal("1799.50")
    assert order.items_subtotal == expected
    assert order.total_price == expected
    assert order.shipping_cost == Decimal("0.00")
    assert sum(item.unit_price * item.quantity for item in order.items.all()) == expected

    # And the arithmetic is held by the database rather than by the service that wrote
    # it. QuerySet.update reaches past every line of Python there is, and the row
    # constraint still refuses a total that does not follow from its parts.
    with pytest.raises(IntegrityError, match="order_total_matches_its_parts"):
        Order.objects.filter(pk=order.pk).update(total_price=Decimal("1.00"))


def test_the_lines_keep_reading_after_the_product_is_renamed_and_the_variant_withdrawn() -> None:
    customer = UserFactory.create()
    variant = a_variant(on_hand=5)
    cart = a_cart_of(customer, (variant, 1))
    order = place_order(
        cart=cart,
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=SHIPPING_METHOD,
    )
    line = order.items.get()
    name_when_bought = line.product_name

    variant.product.name = "Something else entirely"
    variant.product.save(update_fields=["name"])
    variant.name = "renamed"
    variant.is_active = False
    variant.price = Decimal("1.00")
    variant.save(update_fields=["name", "is_active", "price"])

    line.refresh_from_db()
    assert line.product_name == name_when_bought != "Something else entirely"
    assert line.variant_name == "3.60 m, 120 g"
    assert line.variant_sku == variant.sku
    assert line.unit_price == Decimal("2450.00")


def test_the_same_form_posted_twice_places_one_order() -> None:
    customer = UserFactory.create()
    variant = a_variant(on_hand=10)
    cart = a_cart_of(customer, (variant, 2))
    key = new_idempotency_key()

    first = place_order(
        cart=cart,
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=key,
        shipping_method_code=SHIPPING_METHOD,
    )
    second = place_order(
        cart=cart,
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=key,
        shipping_method_code=SHIPPING_METHOD,
    )

    assert first.pk == second.pk
    assert Order.objects.count() == 1
    assert OrderItem.objects.count() == 1
    # The second submission must not reserve a second time either. Two reservations
    # against one order is stock nobody can ever sell and nothing that will release it.
    assert reserved_of(variant) == 2
    assert StockMovement.objects.filter(kind=MovementKind.RESERVATION).count() == 1


# transaction=True: the two submissions run on separate connections, and neither can see
# the other's work from inside a test transaction that never commits.
@pytest.mark.django_db(transaction=True)
def test_two_threads_posting_one_form_place_one_order_and_reserve_once() -> None:
    """The double click, with two real requests in flight at the same moment.

    Corrupted to prove it bites: drop the unique constraint from Order.Meta and take the
    lookup out of _place_order_once, and this fails with two orders and four units
    reserved against a cart of two.
    """
    customer = UserFactory.create()
    variant = a_variant(on_hand=10)
    cart = a_cart_of(customer, (variant, 2))
    key = new_idempotency_key()
    both_ready = threading.Barrier(2)
    outcomes: list[Order | BaseException] = []
    recording = threading.Lock()

    def submit() -> None:
        placed: Order | BaseException
        try:
            both_ready.wait(timeout=30)
            placed = place_order(
                cart=cart,
                customer=customer,
                delivery=DELIVERY,
                idempotency_key=key,
                shipping_method_code=SHIPPING_METHOD,
            )
        # Broad on purpose and only here: the thread has to hand whatever went wrong
        # back to the assertions below, which are where a human sees it.
        except Exception as failure:
            placed = failure
        finally:
            connection.close()
        with recording:
            outcomes.append(placed)

    threads = [threading.Thread(target=submit) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads), "a checkout never finished"
    assert all(isinstance(outcome, Order) for outcome in outcomes), outcomes
    assert Order.objects.count() == 1
    assert {outcome.pk for outcome in outcomes if isinstance(outcome, Order)} == {
        Order.objects.get().pk
    }
    assert reserved_of(variant) == 2
    assert StockMovement.objects.filter(kind=MovementKind.RESERVATION).count() == 1


def test_somebody_elses_key_does_not_hand_over_their_order() -> None:
    """A guessed or overheard key is a refusal, never a window onto another account."""
    somebody = UserFactory.create()
    attacker = UserFactory.create()
    key = new_idempotency_key()
    place_order(
        cart=a_cart_of(somebody, (a_variant(), 1)),
        customer=somebody,
        delivery=DELIVERY,
        idempotency_key=key,
        shipping_method_code=SHIPPING_METHOD,
    )
    attackers_cart = a_cart_of(attacker, (a_variant(), 1))

    with pytest.raises(IdempotencyKeyRejected):
        place_order(
            cart=attackers_cart,
            customer=attacker,
            delivery=DELIVERY,
            idempotency_key=key,
            shipping_method_code=SHIPPING_METHOD,
        )

    assert Order.objects.count() == 1
    assert Order.objects.get().customer == somebody
    # And nothing of the attacker's own checkout happened either.
    assert CartItem.objects.filter(cart=attackers_cart).exists()


def test_a_line_the_warehouse_cannot_cover_leaves_absolutely_nothing_behind() -> None:
    customer = UserFactory.create()
    plenty = a_variant(on_hand=10)
    short = a_variant(on_hand=1)
    cart = a_cart_of(customer, (plenty, 2))
    # Straight into the cart: add_to_cart would refuse a quantity the shelf cannot
    # cover, and the case worth testing is the one where it sold out afterwards.
    CartItem.objects.create(cart=cart, variant=short, quantity=3)

    with pytest.raises(InsufficientStock) as refusal:
        place_order(
            cart=cart,
            customer=customer,
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=SHIPPING_METHOD,
        )

    assert refusal.value.variant_sku == short.sku
    assert refusal.value.requested == 3
    assert refusal.value.available == 1
    assert not Order.objects.exists()
    assert not OrderItem.objects.exists()
    assert not StockMovement.objects.filter(kind=MovementKind.RESERVATION).exists()
    assert (reserved_of(plenty), reserved_of(short)) == (0, 0)
    assert CartItem.objects.filter(cart=cart).count() == 2


@pytest.mark.django_db(transaction=True)
def test_two_customers_racing_for_the_last_unit_leave_one_order() -> None:
    """Corrupted to prove it bites: take reserve_stock out of the checkout and both win."""
    variant = a_variant(on_hand=1)
    first, second = UserFactory.create(), UserFactory.create()
    carts = {customer: a_cart_of(customer, (variant, 1)) for customer in (first, second)}
    both_ready = threading.Barrier(2)
    outcomes: list[BaseException | None] = []
    recording = threading.Lock()

    def check_out(customer: User) -> None:
        failure: BaseException | None = None
        try:
            both_ready.wait(timeout=30)
            place_order(
                cart=carts[customer],
                customer=customer,
                delivery=DELIVERY,
                idempotency_key=new_idempotency_key(),
                shipping_method_code=SHIPPING_METHOD,
            )
        # Broad on purpose and only here, for the reason the double-submit test gives.
        except Exception as raised:
            failure = raised
        finally:
            connection.close()
        with recording:
            outcomes.append(failure)

    threads = [threading.Thread(target=check_out, args=(customer,)) for customer in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads), "a checkout never finished"
    losers = [outcome for outcome in outcomes if outcome is not None]
    assert len(losers) == 1
    # The loser is told the shelf is empty, not that the shop broke.
    assert isinstance(losers[0], InsufficientStock), losers[0]
    assert Order.objects.count() == 1
    assert reserved_of(variant) == 1
    assert StockItem.objects.get(variant=variant).quantity_on_hand == 1


def test_a_variant_withdrawn_while_it_sat_in_the_cart_stops_the_checkout_by_name() -> None:
    customer = UserFactory.create()
    still_sold = a_variant(on_hand=5)
    withdrawn = a_variant(on_hand=5)
    cart = a_cart_of(customer, (still_sold, 1), (withdrawn, 1))
    withdrawn.is_active = False
    withdrawn.save(update_fields=["is_active"])

    with pytest.raises(VariantNoLongerSold) as refusal:
        place_order(
            cart=cart,
            customer=customer,
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=SHIPPING_METHOD,
        )

    assert refusal.value.variant_sku == withdrawn.sku
    assert refusal.value.product_name == withdrawn.product.name
    assert refusal.value.variant_name == withdrawn.name
    assert not Order.objects.exists()
    assert reserved_of(still_sold) == 0
    assert CartItem.objects.filter(cart=cart).count() == 2


def test_an_empty_cart_has_nothing_to_order() -> None:
    customer = UserFactory.create()
    cart = a_cart_of(customer)

    with pytest.raises(EmptyCart):
        place_order(
            cart=cart,
            customer=customer,
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=SHIPPING_METHOD,
        )

    assert not Order.objects.exists()


def test_a_customer_who_never_opened_a_cart_has_nothing_to_order() -> None:
    with pytest.raises(EmptyCart):
        place_order(
            cart=None,
            customer=UserFactory.create(),
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=SHIPPING_METHOD,
        )

    assert not Order.objects.exists()


def test_the_reservation_names_the_order_it_was_made_for() -> None:
    """The ledger holds no foreign key to an order (ADR 0003), so the note is the thread back."""
    customer = UserFactory.create()
    variant = a_variant(on_hand=5)
    cart = a_cart_of(customer, (variant, 1))

    order = place_order(
        cart=cart,
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=SHIPPING_METHOD,
    )

    movement = StockMovement.objects.get(kind=MovementKind.RESERVATION)
    assert movement.note == f"order {order.number}"


@pytest.mark.django_db(transaction=True)
def test_two_carts_racing_with_one_key_leave_one_order_and_refuse_the_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stolen key, raced deliberately so that the database is the one saying no.

    The cart row lock serialises one customer's own checkouts, so the only way two
    inserts of one key can meet is two carts, which is two customers. Both are held past
    the lookup before either commits, and what refuses the second is then the unique
    constraint rather than the lookup -- the half of the guarantee that holds for a
    caller which never took the cart lock, the REST API of stage 5 included.

    Corrupted to prove it bites: widen the constraint check in place_order to catch every
    IntegrityError and the loser is handed the winner's order, address and all.
    """
    key = new_idempotency_key()
    first, second = UserFactory.create(), UserFactory.create()
    carts = {customer: a_cart_of(customer, (a_variant(), 1)) for customer in (first, second)}
    both_past_the_lookup = threading.Barrier(2)

    def pause_between_the_lookup_and_the_insert(lines: Sequence[StockLine], note: str = "") -> None:
        reserve_stock(lines, note=note)
        both_past_the_lookup.wait(timeout=30)

    monkeypatch.setattr(services, "reserve_stock", pause_between_the_lookup_and_the_insert)

    outcomes: list[BaseException | None] = []
    recording = threading.Lock()

    def check_out(customer: User) -> None:
        failure: BaseException | None = None
        try:
            place_order(
                cart=carts[customer],
                customer=customer,
                delivery=DELIVERY,
                idempotency_key=key,
                shipping_method_code=SHIPPING_METHOD,
            )
        # Broad on purpose and only here, for the reason the double-submit test gives.
        except Exception as raised:
            failure = raised
        finally:
            connection.close()
        with recording:
            outcomes.append(failure)

    threads = [threading.Thread(target=check_out, args=(customer,)) for customer in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads), "a checkout never finished"
    losers = [outcome for outcome in outcomes if outcome is not None]
    assert len(losers) == 1
    assert isinstance(losers[0], IdempotencyKeyRejected), losers[0]
    assert Order.objects.count() == 1
    # The refused checkout changed nothing of its own: no reservation, cart intact.
    refused_customer = next(
        customer for customer in (first, second) if not Order.objects.filter(customer=customer)
    )
    assert CartItem.objects.filter(cart=carts[refused_customer]).exists()
    assert StockMovement.objects.filter(kind=MovementKind.RESERVATION).count() == 1


def test_a_refusal_that_is_not_about_the_key_is_not_dressed_up_as_a_repeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the one constraint becomes an idempotent answer, recognised by its name.

    An order number drawn twice is a collision the shop retries, not a customer pressing
    the button twice, and the two must not arrive at the same handler. Corrupted to prove
    it bites: drop the comparison with the constraint name and this second checkout is
    answered with the first customer's order.
    """
    monkeypatch.setattr(services, "generate_order_number", lambda: "AAAAA-11111")
    first, second = UserFactory.create(), UserFactory.create()
    place_order(
        cart=a_cart_of(first, (a_variant(), 1)),
        customer=first,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=SHIPPING_METHOD,
    )

    with pytest.raises(IntegrityError, match="number"):
        place_order(
            cart=a_cart_of(second, (a_variant(), 1)),
            customer=second,
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=SHIPPING_METHOD,
        )

    assert Order.objects.count() == 1


def _priced(customer: User, price: str, *, quantity: int = 1) -> Cart:
    variant = a_variant(on_hand=quantity + 5)
    variant.price = Decimal(price)
    variant.save(update_fields=["price"])
    return a_cart_of(customer, (variant, quantity))


def test_a_priced_shipping_method_adds_its_cost_to_the_total() -> None:
    customer = UserFactory.create()
    cart = _priced(customer, "100.00")

    # Pinned rather than left to whatever language the process happens to have
    # active: shipping.services builds the name with gettext(), eager and
    # therefore sensitive to the active language at the moment place_order runs,
    # which a test outside any request has no other reason to hold still.
    with override("en"):
        order = place_order(
            cart=cart,
            customer=customer,
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=CARRIER_BRANCH,
        )

    # Base fee 70 plus 5 per item, one item, from the mock's default settings.
    assert order.shipping_cost == Decimal("75.00")
    assert order.total_price == order.items_subtotal + order.shipping_cost
    assert order.shipping_method_name == "Carrier branch pickup point"


def test_free_shipping_kicks_in_exactly_at_the_threshold_and_above(settings: Settings) -> None:
    customer = UserFactory.create()
    below = place_order(
        cart=_priced(customer, "1499.00"),
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=CARRIER_BRANCH,
    )
    at = place_order(
        cart=_priced(customer, "1500.00"),
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=CARRIER_BRANCH,
    )

    assert below.shipping_cost > Decimal("0.00")
    assert at.shipping_cost == Decimal("0.00")


def test_courier_is_refused_outside_the_city_it_serves() -> None:
    customer = UserFactory.create()
    cart = a_cart_of(customer, (a_variant(), 1))
    elsewhere = replace(DELIVERY, city="Lviv")

    with pytest.raises(AddressNotServiceable) as refusal:
        place_order(
            cart=cart,
            customer=customer,
            delivery=elsewhere,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=COURIER,
        )

    assert refusal.value.reason == AddressNotServiceable.OUTSIDE_COURIER_CITY
    assert not Order.objects.exists()
    # The refusal happened before anything was reserved.
    assert CartItem.objects.filter(cart=cart).exists()


def test_an_unknown_shipping_method_is_refused_by_name() -> None:
    customer = UserFactory.create()
    cart = a_cart_of(customer, (a_variant(), 1))

    with pytest.raises(UnknownShippingMethod) as refusal:
        place_order(
            cart=cart,
            customer=customer,
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code="teleport",
        )

    assert refusal.value.method_code == "teleport"
    assert not Order.objects.exists()


def test_the_shipping_snapshot_survives_a_later_change_to_the_tariff_settings(
    settings: Settings,
) -> None:
    """A tariff is a setting a shop tunes for a season; an order is what it charged."""
    customer = UserFactory.create()
    order = place_order(
        cart=_priced(customer, "100.00"),
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=CARRIER_BRANCH,
    )
    charged = order.shipping_cost
    charged_name = order.shipping_method_name

    settings.SHIPPING_CARRIER_BASE_FEE = Decimal("999.00")
    settings.SHIPPING_CARRIER_PER_ITEM_FEE = Decimal("999.00")

    order.refresh_from_db()
    assert order.shipping_cost == charged
    assert order.shipping_method_name == charged_name


def test_a_discount_code_comes_off_the_items_and_leaves_the_delivery_alone() -> None:
    """The one arithmetic the whole feature is about. A percentage code applies to what
    was bought and not to what it costs to send: making delivery free is a second policy
    and nobody has decided it.
    """
    customer = UserFactory.create()
    DiscountCodeFactory.create(code="SPRING10", percent_off=Decimal("10.00"))

    order = place_order(
        cart=_priced(customer, "1000.00"),
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=CARRIER_BRANCH,
        discount_code="SPRING10",
    )

    assert order.items_subtotal == Decimal("1000.00")
    assert order.discount_amount == Decimal("100.00")
    assert order.shipping_cost == Decimal("75.00")
    assert order.total_price == Decimal("975.00")


def test_a_code_typed_in_lower_case_is_the_same_code() -> None:
    customer = UserFactory.create()
    DiscountCodeFactory.create(code="SPRING10", percent_off=Decimal("10.00"))

    order = place_order(
        cart=_priced(customer, "1000.00"),
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=SHIPPING_METHOD,
        discount_code="  spring10 ",
    )

    assert order.discount_amount == Decimal("100.00")


def test_placing_an_order_with_a_code_writes_exactly_one_redemption() -> None:
    customer = UserFactory.create()
    code = DiscountCodeFactory.create(code="SPRING10")

    order = place_order(
        cart=_priced(customer, "1000.00"),
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=SHIPPING_METHOD,
        discount_code="SPRING10",
    )

    redemption = DiscountRedemption.objects.get(order=order)
    assert redemption.discount_code == code
    assert redemption.customer == customer
    assert redemption.released_at is None


def test_an_order_without_a_code_records_no_redemption_and_no_discount() -> None:
    customer = UserFactory.create()

    order = place_order(
        cart=_priced(customer, "1000.00"),
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=SHIPPING_METHOD,
    )

    assert order.discount_amount == Decimal("0.00")
    assert not DiscountRedemption.objects.exists()


def test_the_same_checkout_retried_spends_the_code_once() -> None:
    """place_order is idempotent by key, and the redemption inherits that: one key
    places one order, and orders_order's unique constraint on the key is what says so.
    The second call returns the first order without reaching claim_discount at all.
    """
    customer = UserFactory.create()
    DiscountCodeFactory.create(code="ONLYONE", usage_limit=1)
    cart = _priced(customer, "1000.00")
    key = new_idempotency_key()

    first = place_order(
        cart=cart,
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=key,
        shipping_method_code=SHIPPING_METHOD,
        discount_code="ONLYONE",
    )
    second = place_order(
        cart=cart,
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=key,
        shipping_method_code=SHIPPING_METHOD,
        discount_code="ONLYONE",
    )

    assert second.pk == first.pk
    assert DiscountRedemption.objects.count() == 1
    assert Order.objects.count() == 1


def test_a_code_that_cannot_be_used_stops_the_checkout_before_anything_is_reserved() -> None:
    customer = UserFactory.create()
    DiscountCodeFactory.create(code="SPENTOUT", usage_limit=1)
    DiscountRedemptionFactory.create(discount_code=DiscountCode.objects.get(code="SPENTOUT"))
    variant = a_variant(on_hand=5)
    cart = a_cart_of(customer, (variant, 2))

    with pytest.raises(DiscountExhausted):
        place_order(
            cart=cart,
            customer=customer,
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=SHIPPING_METHOD,
            discount_code="SPENTOUT",
        )

    # The redemption that used the code up came with an order of its own, so this asks
    # about the customer who was refused rather than about the table.
    assert not Order.objects.filter(customer=customer).exists()
    assert reserved_of(variant) == 0
    assert CartItem.objects.filter(cart=cart).exists()


def test_a_code_worth_more_than_the_cart_is_refused_rather_than_reaching_the_constraint() -> None:
    """order_total_price_not_negative would refuse the row, and an IntegrityError is not
    something a customer at a checkout may be shown.
    """
    customer = UserFactory.create()
    DiscountCodeFactory.create(code="TOOBIG", percent_off=None, amount_off=Decimal("5000.00"))

    with pytest.raises(DiscountExceedsOrder):
        place_order(
            cart=_priced(customer, "1000.00"),
            customer=customer,
            delivery=DELIVERY,
            idempotency_key=new_idempotency_key(),
            shipping_method_code=SHIPPING_METHOD,
            discount_code="TOOBIG",
        )

    assert not Order.objects.exists()


def test_a_discount_of_the_whole_cart_still_leaves_the_delivery_to_pay() -> None:
    """The edge order_total_price_not_negative sits closest to: nothing for the goods,
    and the carrier still charged. If the discount reached shipping this would be zero.
    """
    customer = UserFactory.create()
    DiscountCodeFactory.create(code="ONTHEHOUSE", percent_off=Decimal("100.00"))

    order = place_order(
        cart=_priced(customer, "1000.00"),
        customer=customer,
        delivery=DELIVERY,
        idempotency_key=new_idempotency_key(),
        shipping_method_code=CARRIER_BRANCH,
        discount_code="ONTHEHOUSE",
    )

    assert order.discount_amount == Decimal("1000.00")
    assert order.items_subtotal == Decimal("1000.00")
    assert order.total_price == Decimal("75.00")
