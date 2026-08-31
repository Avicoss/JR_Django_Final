"""The mock shipping driver: plausible Ukrainian delivery methods, priced by a rule.

The rule is deliberately simple -- a base fee, waived above a threshold that is a
setting rather than a constant, because "free delivery from X" is ordinary retail and
the threshold is the kind of number a shop changes for a season, not code. A real
carrier prices from an API call instead of arithmetic; nothing in the port or in this
driver's shape assumes otherwise, which is the entire point of ADR 0006.
"""

from collections.abc import Sequence
from decimal import Decimal

from django.conf import settings
from django.utils.module_loading import import_string
from django.utils.translation import gettext

from core.money import Money
from shipping.ports import (
    AddressNotServiceable,
    ShippingAddress,
    ShippingLine,
    ShippingMethod,
    ShippingProvider,
    UnknownShippingMethod,
)

SELF_PICKUP = "self_pickup"
COURIER = "courier"
CARRIER_BRANCH = "carrier_branch"


class MockShippingProvider(ShippingProvider):
    """Three methods a Ukrainian tackle shop plausibly offers, priced without an API.

    Self-pickup never charges: the customer comes to the shelf, so nothing moves. The
    other two charge a base fee that free shipping waives above
    settings.SHIPPING_FREE_THRESHOLD; the carrier's also grows with the number of
    items, the way an over-the-counter carrier's parcel fee typically does, while a
    courier's per-stop fee does not.
    """

    def list_methods(self) -> Sequence[ShippingMethod]:
        return (
            ShippingMethod(code=SELF_PICKUP, name=gettext("Pickup from our store")),
            ShippingMethod(
                code=COURIER,
                name=gettext("Courier within %(city)s") % {"city": settings.SHIPPING_COURIER_CITY},
            ),
            ShippingMethod(code=CARRIER_BRANCH, name=gettext("Carrier branch pickup point")),
        )

    def validate_address(self, method_code: str, address: ShippingAddress) -> None:
        self._method_or_raise(method_code)
        if address.country != "UA":
            raise AddressNotServiceable(method_code, AddressNotServiceable.OUTSIDE_UKRAINE)
        if (
            method_code == COURIER
            and address.city.strip().casefold() != settings.SHIPPING_COURIER_CITY.casefold()
        ):
            raise AddressNotServiceable(
                method_code,
                AddressNotServiceable.OUTSIDE_COURIER_CITY,
                detail=settings.SHIPPING_COURIER_CITY,
            )

    def quote(
        self, method_code: str, *, lines: Sequence[ShippingLine], address: ShippingAddress
    ) -> Money:
        self.validate_address(method_code, address)
        currency = settings.SHOP_CURRENCY
        if method_code == SELF_PICKUP:
            return Money(Decimal("0"), currency)
        subtotal = sum(
            (line.unit_price * line.quantity for line in lines), start=Money(Decimal("0"), currency)
        )
        if subtotal.amount >= settings.SHIPPING_FREE_THRESHOLD:
            return Money(Decimal("0"), currency)
        if method_code == COURIER:
            return Money(settings.SHIPPING_COURIER_FEE, currency)
        item_count = sum(line.quantity for line in lines)
        per_item = settings.SHIPPING_CARRIER_PER_ITEM_FEE * item_count
        return Money(settings.SHIPPING_CARRIER_BASE_FEE + per_item, currency)

    def _method_or_raise(self, method_code: str) -> None:
        if method_code not in {method.code for method in self.list_methods()}:
            raise UnknownShippingMethod(method_code)


def get_shipping_provider() -> ShippingProvider:
    """The active delivery driver, read from settings so a new one is a config change.

    The same shape as STORAGES and EMAIL_BACKEND elsewhere in this project: swapping in
    the Nova Poshta driver ADR 0006 anticipates is a settings change and an import path,
    not a change to any caller of this function.
    """
    provider_class: type[ShippingProvider] = import_string(settings.SHIPPING_PROVIDER)
    return provider_class()
