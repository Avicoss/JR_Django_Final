"""Money as a value object: a Decimal amount that never leaves its currency."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from functools import total_ordering

from core.exceptions import InvariantViolation

_CENTS = Decimal("0.01")


def _to_cents(amount: Decimal) -> Decimal:
    """The only place in the codebase where a monetary amount is rounded."""
    return amount.quantize(_CENTS, rounding=ROUND_HALF_UP)


@total_ordering
@dataclass(frozen=True, slots=True)
class Money:
    amount: Decimal
    currency: str

    def __post_init__(self) -> None:
        if isinstance(self.amount, float):
            raise InvariantViolation(
                "Money refuses float: a binary fraction cannot hold a price exactly. "
                "Pass a Decimal, an int or a string."
            )
        if len(self.currency) != 3 or not self.currency.isalpha():
            raise InvariantViolation(
                f"Currency must be a three-letter code, got {self.currency!r}."
            )
        object.__setattr__(self, "amount", _to_cents(Decimal(self.amount)))
        object.__setattr__(self, "currency", self.currency.upper())

    def __str__(self) -> str:
        return f"{self.amount} {self.currency}"

    def __add__(self, other: "Money") -> "Money":
        self._require_same_currency(other)
        return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other: "Money") -> "Money":
        self._require_same_currency(other)
        return Money(self.amount - other.amount, self.currency)

    def __neg__(self) -> "Money":
        return Money(-self.amount, self.currency)

    def __mul__(self, quantity: int | Decimal) -> "Money":
        if not isinstance(quantity, int | Decimal):
            raise InvariantViolation(
                f"Money is multiplied by a quantity, not by {type(quantity).__name__}."
            )
        return Money(self.amount * quantity, self.currency)

    def __lt__(self, other: "Money") -> bool:
        self._require_same_currency(other)
        return self.amount < other.amount

    def _require_same_currency(self, other: "Money") -> None:
        if self.currency != other.currency:
            raise InvariantViolation(
                f"{self.currency} and {other.currency} cannot be combined; convert first."
            )
