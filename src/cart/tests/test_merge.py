"""Login folds the anonymous cart into the account's own (ADR 0002).

The four properties every test below is about: quantities are summed rather than
replaced, the sum is clamped to what the warehouse can cover, folding twice changes
nothing the second time, and two logins arriving together lose no units and duplicate
none.
"""

import threading

import pytest
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore
from django.db import connection, transaction
from django.test import Client

from cart.models import Cart, CartItem
from cart.services import CART_TOKEN_SESSION_KEY, get_cart, merge_anonymous_cart
from cart.tests.factories import AnonymousCartFactory, CustomerCartFactory
from cart.tests.test_services import a_variant, wait_for_a_session_blocked_on_a_lock
from catalog.models import ProductVariant
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def a_session_holding(cart: Cart) -> SessionBase:
    session: SessionBase = SessionStore()
    session[CART_TOKEN_SESSION_KEY] = cart.token
    return session


def a_cart_with(cart: Cart, variant: ProductVariant, quantity: int) -> Cart:
    CartItem.objects.create(cart=cart, variant=variant, quantity=quantity)
    return cart


def test_merging_sums_the_quantities_instead_of_replacing_them() -> None:
    user = UserFactory.create()
    variant = a_variant(on_hand=20)
    a_cart_with(CustomerCartFactory.create(customer=user), variant, 2)
    session = a_session_holding(a_cart_with(AnonymousCartFactory.create(), variant, 3))

    merge_anonymous_cart(user, session)

    line = CartItem.objects.get(cart__customer=user)
    assert line.quantity == 5
    assert CartItem.objects.filter(cart__customer=user).count() == 1


def test_a_variant_only_the_anonymous_cart_had_arrives_as_a_new_line() -> None:
    user = UserFactory.create()
    already_there = a_variant(on_hand=20)
    brought_along = a_variant(on_hand=20)
    a_cart_with(CustomerCartFactory.create(customer=user), already_there, 1)
    session = a_session_holding(a_cart_with(AnonymousCartFactory.create(), brought_along, 4))

    merge_anonymous_cart(user, session)

    lines = {
        line.variant_id: line.quantity for line in CartItem.objects.filter(cart__customer=user)
    }
    assert lines == {already_there.pk: 1, brought_along.pk: 4}


def test_an_account_with_no_cart_yet_gets_one_opened_for_the_merge() -> None:
    user = UserFactory.create()
    variant = a_variant(on_hand=20)
    session = a_session_holding(a_cart_with(AnonymousCartFactory.create(), variant, 2))

    merge_anonymous_cart(user, session)

    assert CartItem.objects.get(cart__customer=user).quantity == 2
    assert Cart.objects.count() == 1


def test_the_sum_is_clamped_to_what_the_warehouse_can_cover() -> None:
    user = UserFactory.create()
    variant = a_variant(on_hand=4)
    a_cart_with(CustomerCartFactory.create(customer=user), variant, 3)
    session = a_session_holding(a_cart_with(AnonymousCartFactory.create(), variant, 3))

    merge_anonymous_cart(user, session)

    assert CartItem.objects.get(cart__customer=user).quantity == 4


def test_clamping_never_takes_back_what_the_account_cart_already_held() -> None:
    # The shelf emptied while the customer was away. Their account cart still says five,
    # and a login is not the moment to quietly reduce it: the line renders as
    # unavailable and checkout is where it is settled.
    user = UserFactory.create()
    variant = a_variant(on_hand=0)
    a_cart_with(CustomerCartFactory.create(customer=user), variant, 5)
    session = a_session_holding(a_cart_with(AnonymousCartFactory.create(), variant, 2))

    merge_anonymous_cart(user, session)

    assert CartItem.objects.get(cart__customer=user).quantity == 5


def test_a_variant_with_nothing_on_the_shelf_still_arrives_rather_than_vanishing() -> None:
    user = UserFactory.create()
    variant = a_variant(on_hand=0)
    CustomerCartFactory.create(customer=user)
    session = a_session_holding(a_cart_with(AnonymousCartFactory.create(), variant, 3))

    merge_anonymous_cart(user, session)

    assert CartItem.objects.get(cart__customer=user).quantity == 1


def test_merging_a_second_time_does_not_double_anything() -> None:
    user = UserFactory.create()
    variant = a_variant(on_hand=20)
    a_cart_with(CustomerCartFactory.create(customer=user), variant, 2)
    anonymous_cart = a_cart_with(AnonymousCartFactory.create(), variant, 3)
    session = a_session_holding(anonymous_cart)

    merge_anonymous_cart(user, session)
    # The session has let go of the token, so a replayed login has nothing to present.
    merge_anonymous_cart(user, session)
    # And presenting it again by hand finds a cart that no longer exists.
    merge_anonymous_cart(user, a_session_holding(anonymous_cart))

    assert CartItem.objects.get(cart__customer=user).quantity == 5


def test_the_old_token_opens_nothing_once_the_merge_is_done() -> None:
    user = UserFactory.create()
    anonymous_cart = a_cart_with(AnonymousCartFactory.create(), a_variant(), 2)
    retired_token = anonymous_cart.token
    session = a_session_holding(anonymous_cart)

    merge_anonymous_cart(user, session)

    assert CART_TOKEN_SESSION_KEY not in session
    assert not Cart.objects.filter(token=retired_token).exists()
    # Somebody who copied the token before the login gets nothing with it either.
    assert get_cart(None, a_session_holding(anonymous_cart)) is None


def test_a_login_carrying_no_anonymous_cart_leaves_the_account_cart_alone() -> None:
    user = UserFactory.create()
    variant = a_variant(on_hand=20)
    a_cart_with(CustomerCartFactory.create(customer=user), variant, 2)

    merge_anonymous_cart(user, SessionStore())

    assert CartItem.objects.get(cart__customer=user).quantity == 2
    # No empty cart was opened for an account that had one already, and none for a
    # login that brought nothing.
    assert Cart.objects.count() == 1


def test_logging_in_merges_the_cart_without_the_view_asking(client: Client) -> None:
    """The signal is wired, and the merge happens wherever a login happens.

    Deliberately driven through the login machinery rather than by calling the service:
    what this asserts is the connection between the two, which is the part that breaks
    silently when the receiver stops being imported.
    """
    user = UserFactory.create()
    variant = a_variant(on_hand=20)
    a_cart_with(CustomerCartFactory.create(customer=user), variant, 1)
    product_url = f"/en/product/{variant.product.slug}/"
    client.post("/en/cart/add/", {"sku": variant.sku, "quantity": 4}, follow=True)
    assert client.session[CART_TOKEN_SESSION_KEY]

    client.force_login(user)

    assert CartItem.objects.get(cart__customer=user).quantity == 5
    assert CART_TOKEN_SESSION_KEY not in client.session
    assert client.get(product_url).status_code == 200


@pytest.mark.django_db(transaction=True)
def test_two_logins_merging_at_once_lose_no_units() -> None:
    """Two devices logging in together must end at the sum of all three carts.

    The account's cart row is what both merges take a lock on, so the second one queues
    behind the first and adds to the quantity the first wrote. Take that lock away and
    the second thread never queues, which is what the wait assertion below is looking
    for.
    """
    user = UserFactory.create()
    variant = a_variant(on_hand=20)
    a_cart_with(CustomerCartFactory.create(customer=user), variant, 1)
    first_session = a_session_holding(a_cart_with(AnonymousCartFactory.create(), variant, 2))
    second_session = a_session_holding(a_cart_with(AnonymousCartFactory.create(), variant, 3))

    _merge_in_two_threads(user, first_session, second_session)

    assert CartItem.objects.filter(cart__customer=user).count() == 1
    assert CartItem.objects.get(cart__customer=user).quantity == 6


@pytest.mark.django_db(transaction=True)
def test_two_logins_replaying_one_token_do_not_double_it() -> None:
    """The same anonymous cart presented twice at once is folded in exactly once."""
    user = UserFactory.create()
    variant = a_variant(on_hand=20)
    a_cart_with(CustomerCartFactory.create(customer=user), variant, 1)
    anonymous_cart = a_cart_with(AnonymousCartFactory.create(), variant, 2)

    _merge_in_two_threads(
        user, a_session_holding(anonymous_cart), a_session_holding(anonymous_cart)
    )

    assert CartItem.objects.get(cart__customer=user).quantity == 3
    assert not Cart.objects.filter(token=anonymous_cart.token).exists()


def _merge_in_two_threads(user: User, first: SessionBase, second: SessionBase) -> None:
    """Run two merges so that the second provably queues behind the first."""
    holding_the_row = threading.Event()
    may_finish = threading.Event()
    failures: dict[str, Exception] = {}

    def merge(contender: str, session: SessionBase, take_the_row_first: bool) -> None:
        try:
            with transaction.atomic():
                if take_the_row_first:
                    # Hold the account's cart row so that the other login is queued by
                    # the database rather than merely running a moment later.
                    Cart.objects.select_for_update().get(customer=user)
                    holding_the_row.set()
                    may_finish.wait(timeout=10)
                merge_anonymous_cart(user, session)
        # A thread's entry point is a boundary: an exception escaping here would be
        # printed and lost, and the assertions would then be about the wrong thing.
        except Exception as exc:
            failures[contender] = exc
        finally:
            connection.close()

    first_thread = threading.Thread(target=merge, args=("first", first, True))
    first_thread.start()
    assert holding_the_row.wait(timeout=10)

    second_thread = threading.Thread(target=merge, args=("second", second, False))
    second_thread.start()
    assert wait_for_a_session_blocked_on_a_lock(), "the second login never queued"

    may_finish.set()
    first_thread.join(timeout=10)
    second_thread.join(timeout=10)

    assert failures == {}


def test_an_empty_anonymous_cart_is_retired_without_disturbing_the_account() -> None:
    user = UserFactory.create()
    variant = a_variant(on_hand=20)
    a_cart_with(CustomerCartFactory.create(customer=user), variant, 2)
    empty_cart = AnonymousCartFactory.create()
    session = a_session_holding(empty_cart)

    merge_anonymous_cart(user, session)

    assert CartItem.objects.get(cart__customer=user).quantity == 2
    assert not Cart.objects.filter(pk=empty_cart.pk).exists()
    assert CART_TOKEN_SESSION_KEY not in session
