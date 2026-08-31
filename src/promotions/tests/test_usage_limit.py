"""The usage limit under real concurrency, which is the only way it can be tested.

Counting redemptions and then writing one more is a read followed by a write, and a read
followed by a write is the shape that sells the last unit twice. promotions.services
answers it the way inventory.services answers overselling -- the code's row is locked
first and every count happens under that lock -- and this file is the proof, in threads,
that the answer holds. A test that called claim_discount twice in a row would pass with
the lock taken out.

The house pattern is inventory.tests.test_reservation's, deliberately, down to the
barrier and the broad except inside the thread: a second style of concurrency test would
be a second thing to get subtly wrong.
"""

import threading
from decimal import Decimal

import pytest
from django.conf import settings
from django.db import connection, transaction

from core.money import Money
from orders.models import Order
from orders.tests.factories import OrderFactory
from promotions.models import DiscountRedemption
from promotions.services import (
    DiscountRefused,
    claim_discount,
    record_redemption,
    release_redemption,
)
from promotions.tests.factories import DiscountCodeFactory
from users.models import User
from users.tests.factories import UserFactory

SUBTOTAL = Money(Decimal("1000.00"), settings.SHOP_CURRENCY)


def spend(code: str, customer: User, order: Order) -> None:
    """One checkout's worth of the discount, in the transaction a checkout would use.

    The two calls orders.services._place_order_once makes, in the order it makes them
    and inside one transaction -- so the lock claim_discount takes is still held when
    record_redemption writes the row that the next caller will count.
    """
    with transaction.atomic():
        claim = claim_discount(code=code, customer=customer, items_subtotal=SUBTOTAL)
        record_redemption(claim, order)


def _race(spenders: list[tuple[User, Order]], code: str) -> list[BaseException | None]:
    """Every spender reaching for the same code at the same instant, one thread each."""
    everybody_ready = threading.Barrier(len(spenders))
    outcomes: list[BaseException | None] = []
    recording = threading.Lock()

    def spend_it(customer: User, order: Order) -> None:
        failure: BaseException | None = None
        try:
            everybody_ready.wait(timeout=30)
            spend(code, customer, order)
        # Broad on purpose and only here: the thread has to hand whatever went wrong
        # back to the assertions below, which are where a human sees it.
        except Exception as raised:
            failure = raised
        finally:
            connection.close()
        with recording:
            outcomes.append(failure)

    threads = [
        threading.Thread(target=spend_it, args=(customer, order)) for customer, order in spenders
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads), "a checkout never finished"
    assert len(outcomes) == len(spenders)
    return outcomes


@pytest.mark.django_db(transaction=True)
def test_twenty_checkouts_racing_for_the_last_use_leave_exactly_one_winner() -> None:
    """Take the select_for_update out of promotions.selectors.lock_discount_code and this
    fails: every thread counts nothing outstanding, every thread is under the limit, and
    twenty orders come out holding a discount the campaign was good for once.
    """
    DiscountCodeFactory.create(code="LASTONE", usage_limit=1, per_customer_limit=1)
    contenders = 20
    spenders = [(customer, OrderFactory.create(customer=customer)) for customer in _customers(20)]

    outcomes = _race(spenders, "LASTONE")

    losers = [outcome for outcome in outcomes if outcome is not None]
    assert len(losers) == contenders - 1
    assert all(isinstance(loser, DiscountRefused) for loser in losers), losers
    assert DiscountRedemption.objects.filter(released_at__isnull=True).count() == 1


@pytest.mark.django_db(transaction=True)
def test_one_customer_racing_their_own_allowance_spends_it_once() -> None:
    """The per-customer limit is counted under the same lock as the total one, so the
    customer with five tabs open is the same race with one account in it.
    """
    DiscountCodeFactory.create(code="ONEEACH", usage_limit=100, per_customer_limit=1)
    customer = UserFactory.create()
    spenders = [(customer, OrderFactory.create(customer=customer)) for _ in range(5)]

    outcomes = _race(spenders, "ONEEACH")

    assert len([outcome for outcome in outcomes if outcome is None]) == 1
    outstanding = DiscountRedemption.objects.filter(customer=customer, released_at__isnull=True)
    assert outstanding.count() == 1


@pytest.mark.django_db(transaction=True)
def test_a_cancellation_and_a_checkout_racing_over_one_code_both_finish() -> None:
    """The lock order, from the other end. A cancellation holds the order row and then
    reaches for the discount code; a checkout holds the cart row and then reaches for the
    same code. Both then take stock rows. Nothing takes a pair of them the other way
    round, so neither of these can be holding what the other is waiting for.
    """
    code = DiscountCodeFactory.create(code="HANDOVER", usage_limit=1, per_customer_limit=1)
    holder, next_in_line = _customers(2)
    held = OrderFactory.create(customer=holder)
    spend("HANDOVER", holder, held)
    waiting_order = OrderFactory.create(customer=next_in_line)
    outcome: dict[str, BaseException | None] = {}
    both_ready = threading.Barrier(2)

    def release_it() -> None:
        try:
            both_ready.wait(timeout=30)
            release_redemption(held.pk)
            outcome["release"] = None
        # Broad on purpose and only here, for the reason _race gives.
        except Exception as raised:
            outcome["release"] = raised
        finally:
            connection.close()

    def take_it() -> None:
        try:
            both_ready.wait(timeout=30)
            spend("HANDOVER", next_in_line, waiting_order)
            outcome["spend"] = None
        # Broad on purpose and only here, for the reason _race gives.
        except Exception as raised:
            outcome["spend"] = raised
        finally:
            connection.close()

    threads = [threading.Thread(target=release_it), threading.Thread(target=take_it)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads), "a transaction never finished"
    assert outcome["release"] is None, outcome["release"]
    # Whichever order they landed in, the campaign is never over its limit: the release
    # either committed first, in which case the second checkout got the use, or it did
    # not, in which case that checkout was refused. Both are correct; a deadlock, a
    # crash, or two outstanding redemptions would not be.
    assert outcome["spend"] is None or isinstance(outcome["spend"], DiscountRefused)
    assert (
        DiscountRedemption.objects.filter(discount_code=code, released_at__isnull=True).count() <= 1
    )


def _customers(count: int) -> list[User]:
    return [UserFactory.create() for _ in range(count)]
