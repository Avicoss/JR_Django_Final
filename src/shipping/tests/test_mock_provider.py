from decimal import Decimal

import pytest
from django.test import override_settings

from core.money import Money
from shipping.ports import (
    AddressNotServiceable,
    ShippingAddress,
    ShippingLine,
    UnknownShippingMethod,
)
from shipping.services import CARRIER_BRANCH, COURIER, SELF_PICKUP, MockShippingProvider

KYIV = ShippingAddress(
    country="UA",
    region="Kyivska",
    city="Kyiv",
    street="Khreshchatyk",
    building="1",
    postal_code="01001",
)
LVIV = ShippingAddress(
    country="UA",
    region="Lvivska",
    city="Lviv",
    street="Svobody",
    building="1",
    postal_code="79000",
)
POLAND = ShippingAddress(
    country="PL",
    region="",
    city="Warsaw",
    street="Marszalkowska",
    building="1",
    postal_code="00-001",
)


def a_line(price: str, quantity: int = 1) -> ShippingLine:
    return ShippingLine(quantity=quantity, unit_price=Money(Decimal(price), "UAH"))


def test_the_shop_offers_three_methods() -> None:
    codes = {method.code for method in MockShippingProvider().list_methods()}
    assert codes == {SELF_PICKUP, COURIER, CARRIER_BRANCH}


def test_self_pickup_never_charges_regardless_of_the_cart() -> None:
    provider = MockShippingProvider()
    cost = provider.quote(SELF_PICKUP, lines=[a_line("50000")], address=LVIV)
    assert cost == Money(Decimal("0"), "UAH")


@override_settings(SHIPPING_COURIER_CITY="Kyiv", SHIPPING_COURIER_FEE=Decimal("90"))
def test_courier_charges_the_flat_fee_below_the_free_threshold() -> None:
    provider = MockShippingProvider()
    cost = provider.quote(COURIER, lines=[a_line("100")], address=KYIV)
    assert cost == Money(Decimal("90"), "UAH")


@override_settings(SHIPPING_COURIER_CITY="Kyiv")
def test_courier_is_not_offered_outside_its_city() -> None:
    provider = MockShippingProvider()
    with pytest.raises(AddressNotServiceable) as refusal:
        provider.quote(COURIER, lines=[a_line("100")], address=LVIV)
    assert refusal.value.reason == AddressNotServiceable.OUTSIDE_COURIER_CITY
    assert refusal.value.detail == "Kyiv"


def test_courier_city_match_ignores_case_and_surrounding_space() -> None:
    provider = MockShippingProvider()
    padded = ShippingAddress(
        country="UA",
        region="Kyivska",
        city="  KYIV  ",
        street="X",
        building="1",
        postal_code="01001",
    )
    provider.validate_address(COURIER, padded)  # does not raise


def test_carrier_branch_charges_a_base_fee_plus_a_per_item_fee() -> None:
    provider = MockShippingProvider()
    cost = provider.quote(CARRIER_BRANCH, lines=[a_line("50", quantity=3)], address=LVIV)
    assert cost == Money(Decimal("70") + Decimal("5") * 3, "UAH")


@override_settings(SHIPPING_FREE_THRESHOLD=Decimal("1500"))
def test_free_shipping_triggers_exactly_at_the_threshold_and_above() -> None:
    provider = MockShippingProvider()
    below = provider.quote(CARRIER_BRANCH, lines=[a_line("1499")], address=LVIV)
    at = provider.quote(CARRIER_BRANCH, lines=[a_line("1500")], address=LVIV)
    above = provider.quote(CARRIER_BRANCH, lines=[a_line("1501")], address=LVIV)

    assert below.amount > Decimal("0")
    assert at == Money(Decimal("0"), "UAH")
    assert above == Money(Decimal("0"), "UAH")


def test_no_method_reaches_outside_ukraine() -> None:
    provider = MockShippingProvider()
    with pytest.raises(AddressNotServiceable) as refusal:
        provider.quote(SELF_PICKUP, lines=[a_line("100")], address=POLAND)
    assert refusal.value.reason == AddressNotServiceable.OUTSIDE_UKRAINE


def test_an_unknown_method_code_is_refused_by_name() -> None:
    provider = MockShippingProvider()
    with pytest.raises(UnknownShippingMethod) as refusal:
        provider.quote("teleport", lines=[a_line("100")], address=KYIV)
    assert refusal.value.method_code == "teleport"

    with pytest.raises(UnknownShippingMethod):
        provider.validate_address("teleport", KYIV)
