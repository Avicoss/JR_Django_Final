"""Read queries over discount codes. Nothing here decides whether one may be spent."""

from django.db.models.functions import Upper

from promotions.models import DiscountCode, canonical_code

# Both lookups below compare UPPER(code) rather than the column, so that they read the
# functional unique index promotions.models declares instead of scanning the table --
# and, more importantly, so that they agree with that index about which rows are the
# same code. A lookup on the raw column would find nothing for a row that reached the
# table without passing through save(), while the index would still have refused a
# second one.
_CANONICAL = Upper("code")


def get_discount_code(code: str) -> DiscountCode | None:
    """The code a customer typed, matched without case, or None if the shop has no such code.

    Reads no lock, so the answer is already history by the time anything acts on it.
    That is the right shape for the checkout page's preview and the wrong one for the
    order itself: promotions.services.claim_discount is what decides, under the row lock.
    """
    return (
        DiscountCode.objects.alias(canonical=_CANONICAL)
        .filter(canonical=canonical_code(code))
        .first()
    )


def lock_discount_code(code: str) -> DiscountCode | None:
    """The same row, with its lock taken and held until the caller's transaction ends.

    Every checkout spending this code queues here, which is what makes counting its
    redemptions and then writing one more an operation nobody can interleave with. Must
    be called inside a transaction; outside one, select_for_update refuses rather than
    quietly returning an unlocked row.
    """
    return (
        DiscountCode.objects.select_for_update()
        .alias(canonical=_CANONICAL)
        .filter(canonical=canonical_code(code))
        .first()
    )
