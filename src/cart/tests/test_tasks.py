from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone

from cart.models import Cart, CartItem
from cart.tasks import purge_abandoned_carts
from cart.tests.factories import AnonymousCartFactory, CustomerCartFactory
from cart.tests.test_services import a_variant

pytestmark = pytest.mark.django_db

RETENTION_DAYS = 30


def last_touched(cart: Cart, days_ago: int) -> Cart:
    # Written past the model on purpose: updated_at is auto_now, so a save would put it
    # back to now and there would be nothing old to purge.
    Cart.objects.filter(pk=cart.pk).update(updated_at=timezone.now() - timedelta(days=days_ago))
    return cart


@override_settings(ANONYMOUS_CART_RETENTION_DAYS=RETENTION_DAYS)
def test_the_purge_deletes_stale_anonymous_carts_and_their_lines() -> None:
    stale = last_touched(AnonymousCartFactory.create(), days_ago=RETENTION_DAYS + 1)
    CartItem.objects.create(cart=stale, variant=a_variant(), quantity=2)

    deleted_count = purge_abandoned_carts()

    assert deleted_count == 1
    assert not Cart.objects.exists()
    assert not CartItem.objects.exists()


@override_settings(ANONYMOUS_CART_RETENTION_DAYS=RETENTION_DAYS)
def test_the_purge_never_touches_a_cart_that_belongs_to_an_account() -> None:
    ancient = last_touched(CustomerCartFactory.create(), days_ago=RETENTION_DAYS * 20)
    CartItem.objects.create(cart=ancient, variant=a_variant(), quantity=1)

    assert purge_abandoned_carts() == 0

    assert Cart.objects.filter(pk=ancient.pk).exists()
    assert CartItem.objects.count() == 1


@override_settings(ANONYMOUS_CART_RETENTION_DAYS=RETENTION_DAYS)
def test_an_anonymous_cart_inside_the_window_is_left_alone() -> None:
    fresh = last_touched(AnonymousCartFactory.create(), days_ago=RETENTION_DAYS - 1)

    assert purge_abandoned_carts() == 0

    assert Cart.objects.filter(pk=fresh.pk).exists()


@override_settings(ANONYMOUS_CART_RETENTION_DAYS=RETENTION_DAYS)
def test_the_purge_reports_carts_deleted_rather_than_rows_deleted() -> None:
    # Two carts of three lines each. A count of rows would say eight and mean nothing.
    for _ in range(2):
        stale = last_touched(AnonymousCartFactory.create(), days_ago=RETENTION_DAYS + 5)
        for _ in range(3):
            CartItem.objects.create(cart=stale, variant=a_variant(), quantity=1)

    assert purge_abandoned_carts() == 2


def test_the_purge_is_on_the_beat_schedule() -> None:
    from django.conf import settings

    entry = settings.CELERY_BEAT_SCHEDULE["purge-abandoned-carts"]

    assert entry["task"] == purge_abandoned_carts.name
