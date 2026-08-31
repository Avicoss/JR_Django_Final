"""The abandoned-cart email (task 9.3): who is a candidate, what the message contains,
and the one-message-per-cart guarantee, queued through the outbox (ADR 0004).

Placing a message on the outbox and delivering it are two different guarantees, the
same split orders.tests.test_notifications documents for order confirmation:
cart.services.enqueue_abandoned_cart_emails is what buys "a row exists after this
commits", and cart.tasks.send_abandoned_cart_email is what buys "exactly one email
reaches the customer no matter how many times that row is delivered".
"""

from datetime import datetime, timedelta

import pytest
from django.conf import settings
from django.core import mail
from django.test import override_settings
from django.utils import timezone, translation
from pytest_django.fixtures import DjangoAssertNumQueries

from cart.models import Cart
from cart.selectors import list_abandoned_cart_candidates
from cart.services import (
    ABANDONED_CART_EMAIL_TASK,
    clear_cart,
    enqueue_abandoned_cart_emails,
)
from cart.tasks import send_abandoned_cart_email, send_abandoned_cart_emails
from cart.tests.factories import AnonymousCartFactory, CartItemFactory, CustomerCartFactory
from cart.tests.test_services import a_variant
from catalog.tests.factories import ProductImageFactory
from core.models import OutboxMessage
from users.models import User
from users.services import opt_out_of_abandoned_cart_emails

pytestmark = pytest.mark.django_db

WINDOW_HOURS = 4

within_a_known_window = override_settings(ABANDONED_CART_EMAIL_WINDOW_HOURS=WINDOW_HOURS)


def stale_customer_cart(hours_ago: int = WINDOW_HOURS + 1, item_count: int = 1) -> Cart:
    """An account cart holding `item_count` lines, last touched `hours_ago` hours back."""
    cart = CustomerCartFactory.create()
    for _ in range(item_count):
        CartItemFactory.create(cart=cart, variant=a_variant())
    # Written past the model: updated_at is auto_now, so a save would put it back to
    # now and there would be nothing stale to find.
    Cart.objects.filter(pk=cart.pk).update(updated_at=timezone.now() - timedelta(hours=hours_ago))
    return cart


def account_of(cart: Cart) -> User:
    # cart.customer is nullable at the type level (an anonymous cart has none); every
    # cart this module builds is a CustomerCartFactory cart and always has one.
    assert cart.customer is not None
    return cart.customer


def _cutoff() -> datetime:
    return timezone.now() - timedelta(hours=WINDOW_HOURS)


# -- the candidate selector ---------------------------------------------------------


@within_a_known_window
def test_a_stale_account_cart_with_items_is_a_candidate() -> None:
    cart = stale_customer_cart()

    candidates = list(list_abandoned_cart_candidates(_cutoff()))

    assert [c.pk for c in candidates] == [cart.pk]


@within_a_known_window
def test_an_anonymous_cart_is_never_a_candidate() -> None:
    cart = AnonymousCartFactory.create()
    CartItemFactory.create(cart=cart, variant=a_variant())
    Cart.objects.filter(pk=cart.pk).update(
        updated_at=timezone.now() - timedelta(hours=WINDOW_HOURS + 1)
    )

    assert list(list_abandoned_cart_candidates(_cutoff())) == []


@within_a_known_window
def test_a_cart_still_inside_the_window_is_not_a_candidate() -> None:
    stale_customer_cart(hours_ago=WINDOW_HOURS - 1)

    assert list(list_abandoned_cart_candidates(_cutoff())) == []


@within_a_known_window
def test_an_empty_account_cart_is_never_a_candidate() -> None:
    """Established rather than assumed (task 9.3's own instruction): a cart with no
    lines -- one nobody has ever shopped from, or one a checkout has just emptied --
    must never be written to about what it holds, because it holds nothing.
    """
    cart = CustomerCartFactory.create()
    Cart.objects.filter(pk=cart.pk).update(
        updated_at=timezone.now() - timedelta(hours=WINDOW_HOURS + 1)
    )

    assert list(list_abandoned_cart_candidates(_cutoff())) == []


@within_a_known_window
def test_checking_out_removes_a_cart_from_the_candidates() -> None:
    """What actually happens to a cart's lines and its updated_at at checkout, checked
    rather than assumed: orders.services.place_order calls cart.services.clear_cart in
    the same transaction that creates the order, which empties the lines and re-stamps
    updated_at through _touch. Both halves independently keep a just-checked-out cart
    out of the candidate query -- this proves the first one alone is already enough.
    """
    cart = stale_customer_cart()

    clear_cart(cart)

    assert list(list_abandoned_cart_candidates(_cutoff())) == []


@within_a_known_window
def test_a_cart_already_emailed_is_never_a_candidate_again() -> None:
    cart = stale_customer_cart()
    Cart.objects.filter(pk=cart.pk).update(abandoned_email_sent_at=timezone.now())

    assert list(list_abandoned_cart_candidates(_cutoff())) == []


@within_a_known_window
def test_an_opted_out_customers_cart_is_never_a_candidate() -> None:
    cart = stale_customer_cart()
    opt_out_of_abandoned_cart_emails(account_of(cart))

    assert list(list_abandoned_cart_candidates(_cutoff())) == []


@within_a_known_window
def test_the_candidate_query_reads_every_cart_and_its_customer_in_one_query(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    """The query this runs on a schedule, over a table with no ceiling on its size, must
    cost the same whether it finds one candidate or ten -- one query for the carts, their
    customers joined on, and nothing that walks back to find who owns each one.
    """
    for _ in range(10):
        stale_customer_cart()

    with django_assert_num_queries(1):
        candidates = list(list_abandoned_cart_candidates(_cutoff()))
        opt_out_flags = [
            account_of(candidate).abandoned_cart_opt_out_at for candidate in candidates
        ]

    assert len(candidates) == 10
    assert opt_out_flags == [None] * 10


# -- enqueuing ------------------------------------------------------------------------


@within_a_known_window
def test_enqueue_queues_one_message_per_candidate_cart() -> None:
    first = stale_customer_cart()
    second = stale_customer_cart()

    queued_count = enqueue_abandoned_cart_emails(_cutoff())

    assert queued_count == 2
    queued_cart_ids = {
        message.payload["cart_id"]
        for message in OutboxMessage.objects.filter(task_name=ABANDONED_CART_EMAIL_TASK)
    }
    assert queued_cart_ids == {first.pk, second.pk}


@within_a_known_window
def test_send_abandoned_cart_emails_is_on_the_beat_schedule() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["send-abandoned-cart-emails"]

    assert entry["task"] == send_abandoned_cart_emails.name


@within_a_known_window
def test_the_periodic_task_queues_candidates_found_by_the_selector() -> None:
    stale_customer_cart()
    stale_customer_cart(hours_ago=WINDOW_HOURS - 1)  # inside the window, not queued

    queued_count = send_abandoned_cart_emails()

    assert queued_count == 1
    assert OutboxMessage.objects.filter(task_name=ABANDONED_CART_EMAIL_TASK).count() == 1


# -- the consumer -----------------------------------------------------------------------


def test_a_message_naming_no_cart_at_all_sends_nothing_and_raises_nothing() -> None:
    """A boundary check rather than a scenario this project's own code can reach: an
    account cart is never deleted (ADR 0002), so this is defensive against a message
    that outlived what it was about, not against anything cart.services still does.
    """
    send_abandoned_cart_email(message_id="msg-1", cart_id=999_999)

    assert len(mail.outbox) == 0


def test_a_cart_with_no_customer_sends_nothing_and_raises_nothing() -> None:
    """The other boundary guard: cart_has_exactly_one_owner refuses a cart with neither
    a customer nor a token, so this row is built the only way the database allows one
    with no customer -- carrying a token instead, the shape an anonymous cart has. No
    code path in cart.services ever turns an account cart into this; the guard exists
    because the column is nullable at the schema level regardless.
    """
    cart = stale_customer_cart()
    Cart.objects.filter(pk=cart.pk).update(customer=None, token="orphaned-token")

    send_abandoned_cart_email(message_id="msg-1", cart_id=cart.pk)

    assert len(mail.outbox) == 0


def test_send_abandoned_cart_email_lists_whats_in_the_cart_and_marks_it_sent() -> None:
    cart = stale_customer_cart()
    variant = cart.items.get().variant

    send_abandoned_cart_email(message_id="msg-1", cart_id=cart.pk)

    assert len(mail.outbox) == 1
    email = mail.outbox[0]
    assert email.to == [account_of(cart).email]
    assert variant.product.name in email.body
    cart.refresh_from_db()
    assert cart.abandoned_email_sent_at is not None


def test_send_abandoned_cart_email_carries_an_opt_out_link() -> None:
    cart = stale_customer_cart()

    send_abandoned_cart_email(message_id="msg-1", cart_id=cart.pk)

    assert "/abandoned-cart-emails/opt-out/" in mail.outbox[0].body


def test_send_abandoned_cart_email_delivered_twice_sends_one_email() -> None:
    cart = stale_customer_cart()

    send_abandoned_cart_email(message_id="msg-1", cart_id=cart.pk)
    send_abandoned_cart_email(message_id="msg-1", cart_id=cart.pk)

    assert len(mail.outbox) == 1


def test_two_outbox_rows_for_the_same_cart_still_send_exactly_one_email() -> None:
    """The tiny window enqueue_abandoned_cart_emails leaves open -- two periodic runs
    both seeing a cart as a candidate before the first message is consumed -- costs a
    redundant outbox row, never a second email. The marker check below is what makes
    that true, and this is the test that would fail if it were removed.
    """
    cart = stale_customer_cart()

    send_abandoned_cart_email(message_id="msg-1", cart_id=cart.pk)
    send_abandoned_cart_email(message_id="msg-2", cart_id=cart.pk)

    assert len(mail.outbox) == 1


def test_a_cart_emptied_before_the_email_sends_is_skipped_and_stays_a_future_candidate() -> None:
    """Task 9.3's own finding: a cart checked out between being selected as a candidate
    and this task actually running must not be written to about goods that are no
    longer there, and skipping it must not spend its one message -- a cart that fills
    up and goes stale again later is a new abandonment.
    """
    cart = stale_customer_cart()
    clear_cart(cart)

    send_abandoned_cart_email(message_id="msg-1", cart_id=cart.pk)

    assert len(mail.outbox) == 0
    cart.refresh_from_db()
    assert cart.abandoned_email_sent_at is None


def test_a_customer_who_opted_out_before_the_email_sends_receives_nothing() -> None:
    cart = stale_customer_cart()
    opt_out_of_abandoned_cart_emails(account_of(cart))

    send_abandoned_cart_email(message_id="msg-1", cart_id=cart.pk)

    assert len(mail.outbox) == 0


def test_the_email_is_written_in_the_carts_own_language_not_the_workers() -> None:
    cart = stale_customer_cart()
    Cart.objects.filter(pk=cart.pk).update(language="ru")

    # The worker has "en" active, the way it would after startup with no request ever
    # having run in this process. The email still comes out in Russian, because the
    # task reads cart.language rather than translation.get_language().
    with translation.override("en"):
        send_abandoned_cart_email(message_id="msg-1", cart_id=cart.pk)

    assert len(mail.outbox) == 1
    assert "корзин" in mail.outbox[0].subject.lower() or "корзин" in mail.outbox[0].body.lower()


def test_the_query_count_for_building_the_email_does_not_grow_with_the_number_of_lines(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    few = stale_customer_cart(item_count=1)
    ProductImageFactory.create(product=few.items.get().variant.product)
    with django_assert_num_queries(4):
        send_abandoned_cart_email(message_id="msg-few", cart_id=few.pk)

    many = stale_customer_cart(item_count=5)
    for item in many.items.select_related("variant__product"):
        ProductImageFactory.create(product=item.variant.product)
    with django_assert_num_queries(4):
        send_abandoned_cart_email(message_id="msg-many", cart_id=many.pk)
