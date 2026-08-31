import threading
import time
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore
from django.db import connection, transaction
from django.utils import timezone, translation

from cart.models import Cart, CartItem
from cart.selectors import get_cart_contents
from cart.services import (
    CART_TOKEN_SESSION_KEY,
    NotEnoughStock,
    add_to_cart,
    get_cart,
    get_or_create_cart,
    remove_from_cart,
    set_cart_item_quantity,
)
from cart.tests.factories import AnonymousCartFactory
from catalog.models import ProductVariant
from catalog.tests.factories import ProductVariantFactory
from core.exceptions import InvariantViolation
from core.money import Money
from inventory.models import MovementKind
from inventory.services import record_movement
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def a_variant(on_hand: int = 10, **kwargs: object) -> ProductVariant:
    variant = ProductVariantFactory.create(**kwargs)
    if on_hand:
        record_movement(variant, MovementKind.RECEIPT, on_hand)
    return variant


def an_empty_session() -> SessionBase:
    session: SessionBase = SessionStore()
    return session


def test_the_same_variant_added_twice_is_one_line_with_the_sum() -> None:
    cart = AnonymousCartFactory.create()
    variant = a_variant()

    add_to_cart(cart, variant, 2)
    add_to_cart(cart, variant, 3)

    line = CartItem.objects.get(cart=cart)
    assert line.variant == variant
    assert line.quantity == 5
    assert CartItem.objects.filter(cart=cart).count() == 1


def test_adding_more_than_the_shelf_holds_is_refused_with_the_figure() -> None:
    cart = AnonymousCartFactory.create()
    variant = a_variant(on_hand=4)

    with pytest.raises(NotEnoughStock) as refusal:
        add_to_cart(cart, variant, 5)

    assert refusal.value.available == 4
    # Refused, not quietly trimmed to four.
    assert not CartItem.objects.filter(cart=cart).exists()


def test_what_is_already_in_the_cart_counts_towards_the_limit() -> None:
    cart = AnonymousCartFactory.create()
    variant = a_variant(on_hand=5)
    add_to_cart(cart, variant, 3)

    with pytest.raises(NotEnoughStock):
        add_to_cart(cart, variant, 3)

    assert CartItem.objects.get(cart=cart).quantity == 3


def test_units_promised_to_open_orders_are_not_offered_to_the_cart() -> None:
    cart = AnonymousCartFactory.create()
    variant = a_variant(on_hand=6)
    record_movement(variant, MovementKind.RESERVATION, 4)

    with pytest.raises(NotEnoughStock) as refusal:
        add_to_cart(cart, variant, 3)

    assert refusal.value.available == 2


def test_a_variant_withdrawn_from_the_catalogue_can_never_be_added() -> None:
    cart = AnonymousCartFactory.create()
    variant = a_variant(on_hand=10, is_active=False)

    with pytest.raises(NotEnoughStock) as refusal:
        add_to_cart(cart, variant, 1)

    assert refusal.value.available == 0


def test_adding_nothing_is_a_programming_error_not_a_stock_one() -> None:
    cart = AnonymousCartFactory.create()

    with pytest.raises(InvariantViolation):
        add_to_cart(cart, a_variant(), 0)


def test_raising_a_quantity_beyond_the_shelf_is_refused() -> None:
    cart = AnonymousCartFactory.create()
    variant = a_variant(on_hand=4)
    add_to_cart(cart, variant, 2)

    with pytest.raises(NotEnoughStock):
        set_cart_item_quantity(cart, variant, 5)

    assert CartItem.objects.get(cart=cart).quantity == 2


def test_lowering_a_quantity_stays_possible_after_the_shelf_empties() -> None:
    cart = AnonymousCartFactory.create()
    variant = a_variant(on_hand=6)
    add_to_cart(cart, variant, 5)
    # Everything on the shelf is now promised to open orders, so nothing is available.
    record_movement(variant, MovementKind.RESERVATION, 6)

    set_cart_item_quantity(cart, variant, 2)

    assert CartItem.objects.get(cart=cart).quantity == 2


def test_updating_a_line_that_is_gone_reports_no_line_rather_than_failing() -> None:
    cart = AnonymousCartFactory.create()

    assert set_cart_item_quantity(cart, a_variant(), 2) is None


def test_a_line_cannot_be_updated_to_nothing() -> None:
    cart = AnonymousCartFactory.create()
    variant = a_variant()
    add_to_cart(cart, variant, 2)

    with pytest.raises(InvariantViolation):
        set_cart_item_quantity(cart, variant, 0)


def test_removing_takes_the_line_and_leaves_the_others() -> None:
    cart = AnonymousCartFactory.create()
    kept = a_variant()
    dropped = a_variant()
    add_to_cart(cart, kept, 1)
    add_to_cart(cart, dropped, 1)

    remove_from_cart(cart, dropped)

    assert [line.variant for line in CartItem.objects.filter(cart=cart)] == [kept]


def test_removing_what_is_not_in_the_cart_is_not_an_error() -> None:
    cart = AnonymousCartFactory.create()

    remove_from_cart(cart, a_variant())

    assert not CartItem.objects.filter(cart=cart).exists()


def test_every_change_touches_the_cart_row_so_the_purge_can_see_it() -> None:
    # The retention job measures a cart's age by cart.updated_at, and adding a line
    # writes the item row, not the cart. Without the touch an anonymous cart in daily
    # use would still be swept away as abandoned.
    cart = AnonymousCartFactory.create()
    variant = a_variant()
    long_ago = timezone.now() - timedelta(days=200)
    Cart.objects.filter(pk=cart.pk).update(updated_at=long_ago)

    add_to_cart(cart, variant, 1)

    cart.refresh_from_db()
    assert cart.updated_at > long_ago


def test_every_change_records_the_language_active_for_the_request() -> None:
    # cart.language feeds the abandoned-cart email (task 9.3), which is written by a
    # worker with no active locale of its own and has to read whichever one the
    # customer was actually browsing in when the cart was last touched.
    cart = AnonymousCartFactory.create()
    variant = a_variant()

    with translation.override("ru"):
        add_to_cart(cart, variant, 1)

    cart.refresh_from_db()
    assert cart.language == "ru"


def test_a_later_change_in_a_different_language_overwrites_the_earlier_one() -> None:
    cart = AnonymousCartFactory.create()
    variant = a_variant()
    with translation.override("ru"):
        add_to_cart(cart, variant, 1)

    with translation.override("en"):
        set_cart_item_quantity(cart, variant, 2)

    cart.refresh_from_db()
    assert cart.language == "en"


def test_the_total_is_the_sum_of_the_lines() -> None:
    cart = AnonymousCartFactory.create()
    add_to_cart(cart, a_variant(price=Decimal("120.50")), 3)
    add_to_cart(cart, a_variant(price=Decimal("2450.00")), 2)

    contents = get_cart_contents(cart)

    assert [line.line_total for line in contents.lines] == [
        Money(Decimal("361.50"), "UAH"),
        Money(Decimal("4900.00"), "UAH"),
    ]
    assert contents.total == Money(Decimal("5261.50"), "UAH")
    assert contents.item_count == 5


def test_an_empty_cart_totals_zero_rather_than_nothing() -> None:
    contents = get_cart_contents(None)

    assert contents.total == Money(Decimal("0.00"), "UAH")
    assert contents.lines == []
    assert contents.item_count == 0


def test_an_anonymous_cart_is_found_again_through_the_session_token() -> None:
    session = an_empty_session()
    anonymous = AnonymousUser()

    cart = get_or_create_cart(anonymous, session)

    assert session[CART_TOKEN_SESSION_KEY] == cart.token
    assert get_or_create_cart(anonymous, session) == cart
    assert get_cart(anonymous, session) == cart
    assert Cart.objects.count() == 1


def test_another_session_sees_none_of_it() -> None:
    get_or_create_cart(AnonymousUser(), an_empty_session())

    assert get_cart(AnonymousUser(), an_empty_session()) is None


def test_a_session_holding_a_retired_token_is_handed_no_cart() -> None:
    session = an_empty_session()
    cart = get_or_create_cart(AnonymousUser(), session)
    cart.delete()

    assert get_cart(AnonymousUser(), session) is None


def test_an_account_gets_its_own_cart_whatever_the_session_says() -> None:
    session = an_empty_session()
    session[CART_TOKEN_SESSION_KEY] = AnonymousCartFactory.create().token
    user = UserFactory.create()

    cart = get_or_create_cart(user, session)

    assert cart.customer == user
    assert cart.token is None
    assert get_or_create_cart(user, session) == cart


def wait_for_a_session_blocked_on_a_lock(timeout: float = 10.0) -> bool:
    """True once Postgres reports another session waiting on a lock in this database."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            blocked_sessions = cursor.fetchone()
        assert blocked_sessions is not None
        if blocked_sessions[0] > 0:
            return True
        time.sleep(0.02)
    return False


@pytest.mark.django_db(transaction=True)
def test_two_additions_of_one_variant_at_once_add_up_to_both() -> None:
    """Two tabs adding the same variant must end at two units in one line.

    Without the row lock in cart.services both threads read an empty cart, both compute
    a quantity of one and both insert; the unique constraint refuses the second and one
    customer's click is lost with an IntegrityError.
    """
    cart = AnonymousCartFactory.create()
    variant = a_variant(on_hand=10)

    holding_the_row = threading.Event()
    may_finish = threading.Event()
    failures: dict[str, Exception] = {}

    def add_one(contender: str, take_the_row_first: bool) -> None:
        try:
            with transaction.atomic():
                if take_the_row_first:
                    # Hold the cart row open so the other contender is provably queued
                    # behind this transaction rather than merely running after it.
                    Cart.objects.select_for_update().get(pk=cart.pk)
                    holding_the_row.set()
                    may_finish.wait(timeout=10)
                add_to_cart(cart, variant, 1)
        # A thread's entry point is a boundary: an exception escaping here would be
        # printed and lost, and the test would then assert on the wrong thing.
        except Exception as exc:
            failures[contender] = exc
        finally:
            connection.close()

    first = threading.Thread(target=add_one, args=("first", True))
    first.start()
    assert holding_the_row.wait(timeout=10)

    second = threading.Thread(target=add_one, args=("second", False))
    second.start()
    assert wait_for_a_session_blocked_on_a_lock(), "the second addition never queued"

    may_finish.set()
    first.join(timeout=10)
    second.join(timeout=10)

    assert failures == {}
    assert CartItem.objects.filter(cart=cart).count() == 1
    assert CartItem.objects.get(cart=cart).quantity == 2
