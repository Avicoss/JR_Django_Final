"""What the shop can do with a campaign from the admin, and what it deliberately cannot."""

from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from orders.tests.factories import OrderFactory
from promotions.models import DiscountCode
from promotions.services import release_redemption
from promotions.tests.factories import DiscountCodeFactory, DiscountRedemptionFactory
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

CODES_URL = reverse("admin:promotions_discountcode_changelist")
REDEMPTIONS_URL = reverse("admin:promotions_discountredemption_changelist")


def a_superuser() -> Client:
    client = Client()
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    return client


def support() -> Client:
    member = UserFactory.create(is_staff=True)
    member.groups.add(Group.objects.get(name="Support"))
    client = Client()
    client.force_login(member)
    return client


def test_the_shop_creates_a_campaign_from_the_admin() -> None:
    response = a_superuser().post(
        reverse("admin:promotions_discountcode_add"),
        {
            "code": "spring25",
            "percent_off": "25.00",
            "amount_off": "",
            "valid_from_0": "2026-09-01",
            "valid_from_1": "00:00:00",
            "valid_until_0": "2026-10-01",
            "valid_until_1": "00:00:00",
            "usage_limit": "500",
            "per_customer_limit": "1",
            "minimum_order_value": "0",
        },
    )

    assert response.status_code == 302, response.context["adminform"].form.errors
    # Typed in lower case and stored in the one form every lookup matches.
    assert DiscountCode.objects.get().code == "SPRING25"


def test_the_change_list_shows_what_a_campaign_takes_off_and_how_much_is_left() -> None:
    code = DiscountCodeFactory.create(code="SPRING10", percent_off=Decimal("10.00"), usage_limit=5)
    DiscountRedemptionFactory.create_batch(2, discount_code=code)
    DiscountCodeFactory.create(code="FLAT250", percent_off=None, amount_off=Decimal("250.00"))

    page = a_superuser().get(CODES_URL).content.decode()

    assert "10.00%" in page
    assert "250.00" in page


def test_a_use_given_back_stops_being_counted_on_the_change_list() -> None:
    """The admin's figure and the checkout's figure are the same filter, so a shop
    reading "3 of 5 used" is reading what the next customer will meet.
    """
    code = DiscountCodeFactory.create(code="COUNTED", usage_limit=5)
    redemptions = DiscountRedemptionFactory.create_batch(3, discount_code=code)
    changelist = a_superuser().get(CODES_URL)
    assert changelist.context["cl"].result_list.get(pk=code.pk).uses_taken_annotation == 3

    release_redemption(redemptions[0].order_id)

    changelist = a_superuser().get(CODES_URL)
    assert changelist.context["cl"].result_list.get(pk=code.pk).uses_taken_annotation == 2


def test_support_reads_who_redeemed_a_code_and_cannot_change_it() -> None:
    """The two halves of the decision in core/migrations/0005: a customer writes in
    asking why they were charged what they were charged, and this is where the answer
    is -- but a redemption already spent cannot be edited into something else without
    the order that took it becoming wrong.
    """
    redemption = DiscountRedemptionFactory.create()
    client = support()

    change_url = reverse("admin:promotions_discountredemption_change", args=[redemption.pk])

    assert client.get(REDEMPTIONS_URL).status_code == 200
    assert client.get(CODES_URL).status_code == 200
    # 200 and not 403: with view but not change, Django renders the row read-only. What
    # has to be refused is the write, which is the line below.
    assert client.get(change_url).status_code == 200
    assert client.post(change_url, {"released_at_0": "2026-01-01"}).status_code == 403
    assert client.get(reverse("admin:promotions_discountcode_add")).status_code == 403


def test_nobody_edits_or_deletes_a_redemption_not_even_a_superuser() -> None:
    """A use comes back by cancelling the order that took it, which is the only event
    that means it. Editing the row by hand would leave a campaign saying something its
    orders do not.
    """
    redemption = DiscountRedemptionFactory.create()
    client = a_superuser()

    change_url = reverse("admin:promotions_discountredemption_change", args=[redemption.pk])
    assert client.post(change_url, {"released_at_0": "2026-01-01"}).status_code == 403
    assert client.get(reverse("admin:promotions_discountredemption_add")).status_code == 403
    assert (
        client.get(
            reverse("admin:promotions_discountredemption_delete", args=[redemption.pk])
        ).status_code
        == 403
    )


def test_a_redemption_is_searchable_by_the_order_number_a_customer_quotes() -> None:
    order = OrderFactory.create()
    DiscountRedemptionFactory.create(order=order, customer=order.customer)

    page = support().get(REDEMPTIONS_URL, {"q": order.number}).content.decode()

    assert order.number in page
