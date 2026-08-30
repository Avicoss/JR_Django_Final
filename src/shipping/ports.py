"""The delivery port checkout depends on: what a carrier is asked, never how it answers.

ADR 0006 accepts one implementation behind this interface today because a second is
already on the roadmap: Nova Poshta, with its own branch directory, a live rate lookup
and a shipment it can track. Nothing here bakes in the mock's arithmetic. `quote()`
takes the raw lines and an address and returns a price, so a driver that gets that price
from an HTTP call fits the same signature as one that computes it from a rule.
`list_methods()` says nothing about how a method prices or delivers, so a branch-based
method and a doorstep one are offered identically, and a branch directory can be added
later as a method a caller asks about, not as a new shape this interface has to grow.
`validate_address()` is asked before a price is trusted, so a driver whose serviceability
depends on a live directory has somewhere to say no without being made to price an
address it cannot reach.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from core.exceptions import DomainError
from core.money import Money


@dataclass(frozen=True, slots=True)
class ShippingAddress:
    """Enough of a delivery address to price it and to say whether it can be reached.

    Its own type rather than orders.models.Order or orders.services.DeliveryDetails: a
    shipping driver has no business depending on the shape of an order, and the REST
    client of stage 5 will build one of these without ever importing orders.
    """

    country: str
    region: str
    city: str
    street: str
    building: str
    postal_code: str


@dataclass(frozen=True, slots=True)
class ShippingLine:
    """One line of what is being shipped, in the shape every driver can price by.

    Quantity and unit price are what the mock's per-item and free-threshold rules need.
    A driver that prices by weight and volume reads those off the catalogue variant the
    caller built this line from; nothing here has to grow a field for that to work, and
    nothing here stops a future line from carrying more than these two.
    """

    quantity: int
    unit_price: Money


@dataclass(frozen=True, slots=True)
class ShippingMethod:
    """One way the shop can get an order to a customer, offered on the checkout page."""

    code: str
    name: str


class ShippingError(DomainError):
    """The shipping port refused something, and the caller can build a sentence about it.

    Each subclass carries the facts a message needs rather than a finished sentence,
    the same way orders.services keeps CheckoutRefused's wording out of its exceptions:
    the driver has no business deciding what language the customer reads.
    """


class UnknownShippingMethod(ShippingError):
    """The code named does not match any method the active driver offers."""

    def __init__(self, method_code: str) -> None:
        super().__init__(f"{method_code!r} is not a delivery method this shop offers.")
        self.method_code = method_code


class AddressNotServiceable(ShippingError):
    """The named method cannot reach this address."""

    # Machine-readable reasons rather than a free-text one, so the caller can pick a
    # translated sentence instead of relaying English out of an exception.
    OUTSIDE_UKRAINE = "outside_ukraine"
    OUTSIDE_COURIER_CITY = "outside_courier_city"

    def __init__(self, method_code: str, reason: str, *, detail: str = "") -> None:
        super().__init__(f"{method_code} cannot reach this address: {reason}")
        self.method_code = method_code
        self.reason = reason
        # The one further fact a message might need -- the city courier is limited to,
        # today -- carried on the refusal so the caller never has to read a setting.
        self.detail = detail


class ShippingProvider(ABC):
    """What checkout can ask a carrier, real or mocked, without knowing which it is."""

    @abstractmethod
    def list_methods(self) -> Sequence[ShippingMethod]:
        """Every delivery method this driver offers, for the checkout page to list."""

    @abstractmethod
    def validate_address(self, method_code: str, address: ShippingAddress) -> None:
        """Raise AddressNotServiceable if `method_code` cannot reach `address`.

        Raises UnknownShippingMethod for a code the driver does not offer at all.
        """

    @abstractmethod
    def quote(
        self, method_code: str, *, lines: Sequence[ShippingLine], address: ShippingAddress
    ) -> Money:
        """The cost of shipping `lines` to `address` by `method_code`.

        Raises UnknownShippingMethod for a code the driver does not offer, and
        AddressNotServiceable for one it offers but cannot deliver to this address.
        """
