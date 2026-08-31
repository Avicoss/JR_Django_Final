"""What a discount code is worth, and the seven ways it can be refused instead."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from core.exceptions import InvariantViolation
from core.money import Money
from orders.tests.factories import OrderFactory
from promotions.models import DiscountCode, DiscountRedemption, canonical_code
from promotions.selectors import get_discount_code
from promotions.services import (
    DiscountAlreadyUsed,
    DiscountExceedsOrder,
    DiscountExhausted,
    DiscountExpired,
    DiscountNotYetValid,
    OrderBelowDiscountMinimum,
    UnknownDiscountCode,
    claim_discount,
    preview_discount,
    record_redemption,
    release_redemption,
)
from promotions.tests.factories import DiscountCodeFactory, DiscountRedemptionFactory
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def money(amount: str) -> Money:
    return Money(Decimal(amount), settings.SHOP_CURRENCY)


def test_a_percentage_comes_off_the_items_subtotal() -> None:
    code = DiscountCodeFactory.create(code="SPRING10", percent_off=Decimal("10.00"))

    discount = preview_discount(
        code="SPRING10", customer=UserFactory.create(), items_subtotal=money("2450.00")
    )

    assert discount == money("245.00")
    assert code.percent_off == Decimal("10.00")


def test_a_fixed_amount_comes_off_whatever_the_subtotal_is() -> None:
    DiscountCodeFactory.create(code="FLAT250", percent_off=None, amount_off=Decimal("250.00"))

    discount = preview_discount(
        code="FLAT250", customer=UserFactory.create(), items_subtotal=money("2450.00")
    )

    assert discount == money("250.00")


def test_a_percentage_that_does_not_divide_evenly_is_rounded_half_up_once() -> None:
    """core.money is the only place this codebase rounds, and this is the one operation
    in the discount that produces a fraction of a kopiyka. 12.5 per cent of 999.99 is
    124.99875, which rounds to 124.99 downwards and 125.00 half-up.
    """
    DiscountCodeFactory.create(code="TWELVEHALF", percent_off=Decimal("12.50"))

    discount = preview_discount(
        code="TWELVEHALF", customer=UserFactory.create(), items_subtotal=money("999.99")
    )

    assert discount == money("125.00")


def test_a_code_is_matched_whatever_case_it_was_typed_in() -> None:
    DiscountCodeFactory.create(code="SPRING25")

    for typed in ("SPRING25", "spring25", "Spring25", "  sPrInG25  "):
        found = get_discount_code(typed)
        assert found is not None, typed
        assert found.code == "SPRING25"


def test_a_code_is_stored_in_one_form_however_it_was_typed() -> None:
    code = DiscountCode.objects.create(
        code="  autumn40  ",
        percent_off=Decimal("40.00"),
        valid_from=timezone.now(),
        valid_until=timezone.now() + timedelta(days=1),
        usage_limit=1,
    )

    code.refresh_from_db()
    assert code.code == "AUTUMN40"
    assert canonical_code(" autumn40 ") == "AUTUMN40"


def test_two_codes_differing_only_in_case_cannot_both_exist() -> None:
    """The functional unique index, not the normalisation above it. save() is bypassed
    on purpose: what has to be impossible is the row, not the code path that writes it.
    """
    DiscountCodeFactory.create(code="SUMMER15")

    with pytest.raises(IntegrityError, match="discount_code_ci_unique"):
        DiscountCode.objects.bulk_create(
            [
                DiscountCode(
                    code="summer15",
                    percent_off=Decimal("5.00"),
                    valid_from=timezone.now(),
                    valid_until=timezone.now() + timedelta(days=1),
                    usage_limit=1,
                )
            ]
        )


def test_a_code_nobody_has_heard_of_is_refused_by_name() -> None:
    with pytest.raises(UnknownDiscountCode) as refusal:
        preview_discount(
            code="NOTACODE", customer=UserFactory.create(), items_subtotal=money("100.00")
        )

    assert refusal.value.discount_code == "NOTACODE"


def test_a_campaign_that_has_not_opened_yet_is_refused() -> None:
    now = timezone.now()
    DiscountCodeFactory.create(
        code="NEXTWEEK", valid_from=now + timedelta(days=7), valid_until=now + timedelta(days=14)
    )

    with pytest.raises(DiscountNotYetValid):
        preview_discount(
            code="NEXTWEEK", customer=UserFactory.create(), items_subtotal=money("100.00")
        )


def test_a_campaign_that_has_closed_is_refused() -> None:
    now = timezone.now()
    DiscountCodeFactory.create(
        code="LASTYEAR", valid_from=now - timedelta(days=14), valid_until=now - timedelta(days=7)
    )

    with pytest.raises(DiscountExpired):
        preview_discount(
            code="LASTYEAR", customer=UserFactory.create(), items_subtotal=money("100.00")
        )


def test_a_campaign_whose_uses_are_all_taken_is_refused() -> None:
    code = DiscountCodeFactory.create(code="ONLYTWO", usage_limit=2)
    DiscountRedemptionFactory.create_batch(2, discount_code=code)

    with pytest.raises(DiscountExhausted):
        preview_discount(
            code="ONLYTWO", customer=UserFactory.create(), items_subtotal=money("100.00")
        )


def test_a_customer_who_has_had_their_allowance_is_refused_and_told_what_it_was() -> None:
    code = DiscountCodeFactory.create(code="ONEEACH", usage_limit=100, per_customer_limit=2)
    customer = UserFactory.create()
    for _ in range(2):
        DiscountRedemptionFactory.create(
            discount_code=code, customer=customer, order=OrderFactory.create(customer=customer)
        )

    with pytest.raises(DiscountAlreadyUsed) as refusal:
        preview_discount(code="ONEEACH", customer=customer, items_subtotal=money("100.00"))

    assert refusal.value.per_customer_limit == 2
    # Somebody else's allowance is untouched by this one, which is the whole point of
    # counting per customer rather than in total.
    assert preview_discount(
        code="ONEEACH", customer=UserFactory.create(), items_subtotal=money("100.00")
    ) == money("10.00")


def test_a_cart_below_the_threshold_is_refused_and_told_the_threshold() -> None:
    DiscountCodeFactory.create(code="BIGORDER", minimum_order_value=Decimal("2000.00"))

    with pytest.raises(OrderBelowDiscountMinimum) as refusal:
        preview_discount(
            code="BIGORDER", customer=UserFactory.create(), items_subtotal=money("1999.99")
        )

    assert refusal.value.minimum_order_value == Decimal("2000.00")
    assert preview_discount(
        code="BIGORDER", customer=UserFactory.create(), items_subtotal=money("2000.00")
    ) == money("200.00")


def test_the_threshold_is_measured_against_the_items_and_not_against_the_total() -> None:
    """Shipping is outside what a discount applies to, so it cannot be what qualifies an
    order for one either. A 1950 cart with 70 of delivery is a 1950 cart here.
    """
    DiscountCodeFactory.create(code="ITEMSONLY", minimum_order_value=Decimal("2000.00"))

    with pytest.raises(OrderBelowDiscountMinimum):
        preview_discount(
            code="ITEMSONLY", customer=UserFactory.create(), items_subtotal=money("1950.00")
        )


def test_a_fixed_amount_worth_more_than_the_goods_is_refused_before_the_database_sees_it() -> None:
    """order_total_price_not_negative would refuse the order this produced, and an
    IntegrityError reaching a customer is a defect rather than an answer.
    """
    DiscountCodeFactory.create(code="TOOBIG", percent_off=None, amount_off=Decimal("500.00"))

    with pytest.raises(DiscountExceedsOrder):
        preview_discount(
            code="TOOBIG", customer=UserFactory.create(), items_subtotal=money("499.99")
        )


def test_a_fixed_amount_equal_to_the_goods_is_allowed_and_leaves_nothing_to_pay() -> None:
    DiscountCodeFactory.create(code="EXACTLY", percent_off=None, amount_off=Decimal("500.00"))

    discount = preview_discount(
        code="EXACTLY", customer=UserFactory.create(), items_subtotal=money("500.00")
    )

    assert discount == money("500.00")


def test_a_row_that_is_neither_a_percentage_nor_an_amount_is_a_defect_and_says_so() -> None:
    """The guard fires exactly when the constraint it names is gone, so the constraint is
    dropped to produce the row. The DDL is inside this test's own transaction and goes
    back with it; what is being asserted is that the service reports a broken invariant
    rather than pricing the campaign at nothing and quietly charging full price.
    """
    code = DiscountCodeFactory.create(code="BROKEN")
    with connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE promotions_discountcode DROP CONSTRAINT discount_code_percentage_or_amount"
        )
    DiscountCode.objects.filter(pk=code.pk).update(percent_off=None, amount_off=None)

    with pytest.raises(InvariantViolation):
        preview_discount(
            code="BROKEN", customer=UserFactory.create(), items_subtotal=money("100.00")
        )


def test_the_database_refuses_a_code_that_is_both_a_percentage_and_an_amount() -> None:
    with pytest.raises(IntegrityError, match="discount_code_percentage_or_amount"):
        DiscountCodeFactory.create(percent_off=Decimal("10.00"), amount_off=Decimal("50.00"))


@pytest.mark.parametrize(
    ("attributes", "constraint"),
    [
        ({"percent_off": Decimal("0.00")}, "discount_code_percentage_within_bounds"),
        ({"percent_off": Decimal("100.01")}, "discount_code_percentage_within_bounds"),
        (
            {"percent_off": None, "amount_off": Decimal("0.00")},
            "discount_code_amount_positive",
        ),
        ({"usage_limit": 0}, "discount_code_usage_limit_positive"),
        ({"per_customer_limit": 0}, "discount_code_per_customer_limit_positive"),
        ({"minimum_order_value": Decimal("-1.00")}, "discount_code_minimum_not_negative"),
        ({"code": ""}, "discount_code_not_empty"),
    ],
)
def test_the_database_refuses_a_campaign_that_makes_no_sense(
    attributes: dict[str, object], constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        DiscountCodeFactory.create(**attributes)


def test_the_database_refuses_a_window_that_closes_before_it_opens() -> None:
    now = timezone.now()

    with pytest.raises(IntegrityError, match="discount_code_window_ordered"):
        DiscountCodeFactory.create(valid_from=now, valid_until=now - timedelta(seconds=1))


def test_claiming_a_code_records_a_use_and_the_next_customer_sees_it_gone() -> None:
    code = DiscountCodeFactory.create(code="ONLYONE", usage_limit=1)
    first = UserFactory.create()
    order = OrderFactory.create(customer=first)

    with transaction.atomic():
        claim = claim_discount(code="onlyone", customer=first, items_subtotal=money("1000.00"))
        redemption = record_redemption(claim, order)

    assert claim.amount == money("100.00")
    assert redemption.discount_code == code
    assert redemption.customer == first
    assert redemption.released_at is None
    with pytest.raises(DiscountExhausted):
        preview_discount(
            code="ONLYONE", customer=UserFactory.create(), items_subtotal=money("1000.00")
        )


def test_a_use_given_back_stops_counting_without_the_row_disappearing() -> None:
    """Deleting the row would be the easy way and would lose exactly what a counter
    already could not say: that this order once carried this code, and when.
    """
    code = DiscountCodeFactory.create(code="GIVEBACK", usage_limit=1)
    redemption = DiscountRedemptionFactory.create(discount_code=code)

    assert release_redemption(redemption.order_id) is True

    redemption.refresh_from_db()
    assert redemption.released_at is not None
    assert DiscountRedemption.objects.filter(pk=redemption.pk).exists()
    assert preview_discount(
        code="GIVEBACK", customer=UserFactory.create(), items_subtotal=money("1000.00")
    ) == money("100.00")


def test_releasing_twice_gives_one_use_back_and_says_so() -> None:
    redemption = DiscountRedemptionFactory.create()

    assert release_redemption(redemption.order_id) is True
    assert release_redemption(redemption.order_id) is False

    assert DiscountRedemption.objects.filter(released_at__isnull=False).count() == 1


def test_releasing_an_order_that_never_carried_a_code_is_an_answer_not_a_failure() -> None:
    assert release_redemption(OrderFactory.create().pk) is False


def test_one_order_cannot_hold_two_redemptions() -> None:
    """The second half of what makes a retried checkout spend one use. The first half is
    order_idempotency_key_unique, which stops the second order existing at all; this is
    what would refuse a second redemption if one ever got that far.
    """
    redemption = DiscountRedemptionFactory.create()

    with pytest.raises(IntegrityError):
        DiscountRedemptionFactory.create(order=redemption.order, customer=redemption.customer)
