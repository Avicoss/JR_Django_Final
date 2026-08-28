from decimal import Decimal

import pytest

from core.exceptions import InvariantViolation
from core.money import Money


def test_float_amount_is_refused() -> None:
    with pytest.raises(InvariantViolation):
        Money(19.99, "UAH")  # type: ignore[arg-type]  # passing a float is what is under test


def test_adding_two_currencies_is_refused() -> None:
    with pytest.raises(InvariantViolation):
        Money(Decimal("10.00"), "UAH") + Money(Decimal("10.00"), "USD")


def test_comparing_two_currencies_is_refused() -> None:
    with pytest.raises(InvariantViolation):
        assert Money(Decimal("10.00"), "UAH") < Money(Decimal("10.00"), "USD")


def test_half_a_cent_rounds_up() -> None:
    assert Money(Decimal("0.005"), "UAH").amount == Decimal("0.01")
    assert Money(Decimal("2.675"), "UAH").amount == Decimal("2.68")
    assert (Money(Decimal("0.015"), "UAH") + Money(Decimal("0"), "UAH")).amount == Decimal("0.02")


def test_multiplying_by_a_quantity_is_exact() -> None:
    assert Money(Decimal("19.99"), "UAH") * 3 == Money(Decimal("59.97"), "UAH")
    assert Money(Decimal("0.10"), "UAH") * 3 == Money(Decimal("0.30"), "UAH")


def test_money_is_not_multiplied_by_money() -> None:
    with pytest.raises(InvariantViolation):
        Money(Decimal("2.00"), "UAH") * Money(Decimal("3.00"), "UAH")  # type: ignore[operator]  # the rule under test
