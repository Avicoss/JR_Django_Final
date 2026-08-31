"""Spending a discount code, and giving the use back when the order comes to nothing.

The rule this module exists to hold is the one a counter cannot: a code may be spent
`usage_limit` times and no more, however many customers reach for the last one at the
same instant. It is held the way ADR 0003 holds the ban on overselling -- the code's row
is locked, the outstanding redemptions are counted under that lock, and the row that
records the new one is written before the lock is let go. Two checkouts therefore do not
both read "one use left"; the second reads what the first actually did.

Where that lock is taken matters as much as that it is taken. It goes after the cart row
a checkout already holds and after the order row a cancellation already holds, and
before any stock row either of them will take. The note in orders.services._cancel_and_release
is the other half of the same rule; between them there is one order over the three kinds
of row this shop locks, and no pair of transactions can hold two of them the other way
round.

Nothing here writes to an order. What a discount is worth comes back as a Money and the
checkout puts it in `discount_amount`, where `order_total_matches_its_parts` is waiting
to check the arithmetic.
"""

from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core.exceptions import DomainError, InvariantViolation
from core.money import Money
from orders.models import Order
from promotions.models import DiscountCode, DiscountRedemption
from promotions.selectors import get_discount_code, lock_discount_code
from users.models import User

_PER_CENT = Decimal(100)


class DiscountRefused(DomainError):
    """The code was not applied, and the customer can be told exactly which reason it was.

    Every subclass below is an ordinary answer rather than a failure, and each is a
    different sentence: a customer who mistyped a code, one who is a day early, one who
    arrived after the campaign closed and one whose cart is too small all have something
    different to do next, and a storefront that told them all "this code cannot be used"
    would help none of them. The API switches on the codes registered for these in
    core.api.exceptions for the same reason.
    """


class UnknownDiscountCode(DiscountRefused):
    """No campaign matches what was typed, in any capitalisation."""

    def __init__(self, code: str) -> None:
        super().__init__(f"{code!r} is not a discount code this shop offers.")
        # Not `code`: core.api.exceptions merges an exception's own fields into a body
        # whose `code` key is the stable machine-readable reason, and a discount code
        # that overwrote it would leave the client with no reason at all.
        self.discount_code = code


class DiscountNotYetValid(DiscountRefused):
    """The campaign has not opened yet."""


class DiscountExpired(DiscountRefused):
    """The campaign has closed."""


class DiscountExhausted(DiscountRefused):
    """Every use of this code has been spent by somebody."""


class DiscountAlreadyUsed(DiscountRefused):
    """This customer has spent their own allowance of this code.

    Carries the allowance, because a code good for one order and a code good for three
    are different messages and the storefront cannot read the number back out of a
    sentence.
    """

    def __init__(self, per_customer_limit: int) -> None:
        super().__init__(f"This account has already used this code {per_customer_limit} time(s).")
        self.per_customer_limit = per_customer_limit


class OrderBelowDiscountMinimum(DiscountRefused):
    """The cart is worth less than the campaign asks for.

    Carries the threshold for the reason InsufficientStock carries the figure it refused
    against: the customer has to be told how much they would have to spend, and reading
    it back out of a message, or asking the campaign a second time from the view, would
    answer from a different moment than the one that said no.
    """

    def __init__(self, minimum_order_value: Decimal) -> None:
        super().__init__(f"This code applies to orders of {minimum_order_value} and above.")
        self.minimum_order_value = minimum_order_value


class DiscountExceedsOrder(DiscountRefused):
    """A fixed amount worth more than the goods it would come off.

    order_total_price_not_negative would refuse the order this produced, and an
    IntegrityError arriving at a customer is a defect rather than an answer. It is also
    not only about going below zero: the discount applies to the items subtotal and
    never to delivery (nothing here may quietly make shipping free), so a discount
    larger than that subtotal is out of bounds well before the total is.
    """


@dataclass(frozen=True)
class DiscountClaim:
    """A code held under its row lock, and what it is worth to the order being placed.

    Returned by claim_discount and handed straight back to record_redemption once the
    order exists. It is not a promise that survives the transaction: the lock is, and
    the lock ends with the transaction.
    """

    discount_code: DiscountCode
    customer: User
    amount: Money


def preview_discount(*, code: str, customer: User, items_subtotal: Money) -> Money:
    """What this code would take off this subtotal, promising nothing.

    For the checkout page, which shows the figure before anybody has decided to buy.
    Read without the row lock claim_discount takes, so a code with one use left can
    preview for two customers at once and only one of them will get it -- the same
    relationship cart.selectors.map_available_quantities has with the reservation that
    actually decides.

    Every rule is the same rule claim_discount applies, because it is literally the same
    function underneath. Only the lock differs.

    Raises the DiscountRefused subclass that names why, exactly as claim_discount does.
    """
    discount_code = get_discount_code(code)
    if discount_code is None:
        raise UnknownDiscountCode(code)
    return _discount_on(discount_code, customer, items_subtotal)


def claim_discount(*, code: str, customer: User, items_subtotal: Money) -> DiscountClaim:
    """Take the code's row lock, check every rule under it, and say what it is worth.

    Called inside the transaction that places the order, and before any stock row is
    locked. The lock is held until that transaction commits, so the count taken here
    still describes the table when record_redemption adds to it a moment later, and a
    second checkout reading the same count is queued behind this one rather than beside
    it.

    Raises UnknownDiscountCode, DiscountNotYetValid, DiscountExpired, DiscountExhausted,
    DiscountAlreadyUsed, OrderBelowDiscountMinimum or DiscountExceedsOrder.
    """
    discount_code = lock_discount_code(code)
    if discount_code is None:
        raise UnknownDiscountCode(code)
    return DiscountClaim(
        discount_code=discount_code,
        customer=customer,
        amount=_discount_on(discount_code, customer, items_subtotal),
    )


def record_redemption(claim: DiscountClaim, order: Order) -> DiscountRedemption:
    """Write down that this order spent this code, still under the lock claim took."""
    return DiscountRedemption.objects.create(
        discount_code=claim.discount_code, order=order, customer=claim.customer
    )


def release_redemption(order_id: int) -> bool:
    """Give back the use an order was holding, whatever it was that ended the order.

    False when the order carried no code, or when its use has already come back. Both
    are ordinary answers: most orders have no redemption to release, and the caller that
    cancels is already the only one that reaches this line.

    Called from the cancellation path with the order row locked and before any stock row
    is, which is the same order claim_discount is taken in. The code's own row lock is
    taken here as well, so the count another checkout is reading under it cannot move
    while this release is being decided -- the count would be conservative rather than
    wrong without it, but "the outstanding uses of a code only ever change under its
    row lock" is worth being one sentence with no exception in it.
    """
    with transaction.atomic():
        redemption = DiscountRedemption.objects.filter(order_id=order_id).first()
        if redemption is None:
            return False
        DiscountCode.objects.select_for_update().get(pk=redemption.discount_code_id)
        # A filtered update rather than reading released_at and then writing it: one
        # statement decides and acts, and its row count is the answer. Nothing here has
        # to trust that the read and the write saw the same row.
        released_count = DiscountRedemption.objects.filter(
            pk=redemption.pk, released_at__isnull=True
        ).update(released_at=timezone.now())
    return bool(released_count)


def _discount_on(discount_code: DiscountCode, customer: User, items_subtotal: Money) -> Money:
    """Every rule about whether this code may be spent here, and what it is worth if so.

    The order of the questions is the order the answers are useful in. A campaign that
    is closed or spent out is closed or spent out whatever the cart holds, so telling a
    customer to add another rod first would be advice that leads nowhere; the threshold
    is only worth mentioning once the code is otherwise good.
    """
    now = timezone.now()
    if now < discount_code.valid_from:
        raise DiscountNotYetValid(
            f"This code can be used from {discount_code.valid_from:%Y-%m-%d}."
        )
    if now >= discount_code.valid_until:
        raise DiscountExpired(f"This code expired on {discount_code.valid_until:%Y-%m-%d}.")
    outstanding = discount_code.redemptions.filter(released_at__isnull=True)
    if outstanding.count() >= discount_code.usage_limit:
        raise DiscountExhausted("Every use of this code has been taken.")
    if outstanding.filter(customer=customer).count() >= discount_code.per_customer_limit:
        raise DiscountAlreadyUsed(discount_code.per_customer_limit)
    if items_subtotal.amount < discount_code.minimum_order_value:
        raise OrderBelowDiscountMinimum(discount_code.minimum_order_value)
    amount = _face_value(discount_code, items_subtotal)
    if amount > items_subtotal:
        raise DiscountExceedsOrder("This code is worth more than the items it applies to.")
    return amount


def _face_value(discount_code: DiscountCode, items_subtotal: Money) -> Money:
    percent_off = discount_code.percent_off
    if percent_off is not None:
        # Money quantizes with ROUND_HALF_UP in core.money, which is the only place in
        # this codebase that rounds an amount, so a percentage rounds there too.
        return items_subtotal * (percent_off / _PER_CENT)
    amount_off = discount_code.amount_off
    if amount_off is None:
        # discount_code_percentage_or_amount makes this row impossible, so reaching here
        # means the constraint is gone rather than that a campaign was set up badly.
        raise InvariantViolation(
            f"Discount code {discount_code.code} is neither a percentage nor an amount."
        )
    return Money(amount_off, items_subtotal.currency)
