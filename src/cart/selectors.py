"""Read queries over the cart. Nothing here resolves which cart is being looked at."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from django.conf import settings
from django.db.models import Exists, F, OuterRef, QuerySet, Sum, Value
from django.db.models.functions import Coalesce

from cart.models import Cart, CartItem
from core.money import Money
from inventory.models import StockItem


@dataclass(frozen=True)
class CartLine:
    """One cart item with everything the page shows about it already worked out."""

    item: CartItem
    quantity_available: int
    is_available: bool
    line_total: Money


@dataclass(frozen=True)
class CartContents:
    lines: list[CartLine]
    total: Money
    item_count: int


def map_available_quantities(variant_ids: Iterable[int]) -> dict[int, int]:
    """How many of each variant the ledger currently allows, in one query.

    A variant the ledger has never touched has no StockItem row and is simply absent
    from the result; so is one withdrawn from the catalogue, which may still have units
    on a shelf but none the shop is offering. Every caller reads the map with a default
    of zero, which is the honest answer in both cases.

    This is a convenience figure and not a guarantee. It is read without a lock, so it
    is already history by the time it is acted on; the promise that stock is not
    oversold is made at checkout, under select_for_update, by inventory.services
    (ADR 0003).
    """
    return dict(
        StockItem.objects.filter(variant_id__in=list(variant_ids), variant__is_active=True)
        .annotate(available=F("quantity_on_hand") - F("quantity_reserved"))
        .values_list("variant_id", "available")
    )


def list_cart_items(cart: Cart) -> QuerySet[CartItem]:
    """A cart's lines with everything the page renders, and the stock figure, in one query.

    quantity_available is annotated rather than walked to through the variant's stock
    row, because a cart of ten lines reading item.variant.stock is the N+1 this page
    would be judged by. Coalesce is what keeps a variant the ledger has never touched
    rendering as unavailable instead of the outer join handing back NULL.
    """
    items: QuerySet[CartItem] = (
        CartItem.objects.filter(cart=cart)
        .select_related("variant", "variant__product", "variant__product__brand")
        .prefetch_related("variant__product__images")
        # An index payload, not content: the cart renders none of the three search
        # vectors and a full description's worth of tsvector per line would be the
        # largest thing on the wire.
        .defer(
            "variant__product__search_vector_uk",
            "variant__product__search_vector_ru",
            "variant__product__search_vector_en",
        )
        .annotate(
            quantity_available=Coalesce(F("variant__stock__quantity_on_hand"), Value(0))
            - Coalesce(F("variant__stock__quantity_reserved"), Value(0))
        )
    )
    return items


def get_cart_contents(cart: Cart | None) -> CartContents:
    """The lines, the total and the item count of a cart, or an empty cart's answer."""
    zero = Money(Decimal("0"), settings.SHOP_CURRENCY)
    if cart is None:
        return CartContents(lines=[], total=zero, item_count=0)

    lines = []
    total = zero
    item_count = 0
    for item in list_cart_items(cart):
        # Annotated by list_cart_items above, not a field django-stubs can see on the
        # model.
        quantity_available: int = item.quantity_available  # type: ignore[attr-defined]
        line_total = item.variant.price_money * item.quantity
        lines.append(
            CartLine(
                item=item,
                quantity_available=quantity_available,
                # A variant withdrawn from the catalogue, or one the warehouse can no
                # longer cover, stays in the cart and is shown as unavailable. Dropping
                # the line instead would take a customer's stated intention away
                # without telling them, and the page has to render either way.
                is_available=item.variant.is_active and quantity_available >= item.quantity,
                line_total=line_total,
            )
        )
        total = total + line_total
        item_count += item.quantity
    return CartContents(lines=lines, total=total, item_count=item_count)


def list_abandoned_cart_candidates(older_than: datetime) -> QuerySet[Cart]:
    """Account carts due an abandoned-cart message: full, stale, unwritten to, opted in.

    Four conditions, every one of them load-bearing:

    - customer__isnull=False. An anonymous cart has no address to write to at all
      (task 9.3's own decision), and the account carts this excludes are exactly the
      ones cart.tasks.purge_abandoned_carts is free to delete out from under a query
      that assumed they would still be here.
    - Exists(...) rather than items__isnull=False. A cart is not a candidate with
      nothing in it -- an account that has never shopped, or one whose cart was
      emptied by checkout, which also re-stamps updated_at (cart.services.clear_cart
      calls _touch), so the second half of this filter would have excluded it anyway
      on a fresh cart. Exists is a semi-join: it answers "does at least one line exist"
      without pulling any of them back or multiplying the cart row per line, which
      items__isnull=False under .distinct() would do at the cost of a query the
      planner has to deduplicate afterwards.
    - abandoned_email_sent_at__isnull=True. The whole of "one message per cart, ever":
      once the consumer has actually sent it, this cart never appears in this query
      again, whatever it holds or how old it gets.
    - customer__abandoned_cart_opt_out_at__isnull=True. Where opting out is honoured
      (task 9.3's decision that this is the selector's job, not the consumer's): a
      customer who opted out is simply never a candidate, rather than being selected
      and then silently skipped further down the pipeline.

    select_related("customer") joins the one row the caller needs an email address and
    an opt-out flag from, in the same query -- the whole point being that this runs on
    a schedule, over a table with no ceiling on its size, and must cost the same query
    whether it finds one candidate or ten thousand.

    No index was added for this query. One shaped like cart_anonymous_stale_idx was
    built and measured (EXPLAIN, seeded to a realistic 200 006 and then 2 000 006
    carts, about 2.7 per cent of them true candidates) and left the plan unchanged
    either way -- see cart.models.Cart.Meta for the reading. The Exists join against
    cart_cartitem already gives the planner a cheap, sorted path into this table that
    an index on updated_at could not improve on.


    Everybody with an account who has not asked to stop is written to, rather than
    only those who asked to be. That is the owner's decision, taken on 31 August
    2026, not an engineering one -- recorded here because a reader meeting a query
    over every account will otherwise either be alarmed by it or narrow it "to be
    safe", and both are worse than knowing who decided.
    """
    has_a_line = CartItem.objects.filter(cart=OuterRef("pk"))
    return (
        Cart.objects.filter(
            customer__isnull=False,
            abandoned_email_sent_at__isnull=True,
            customer__abandoned_cart_opt_out_at__isnull=True,
            updated_at__lt=older_than,
        )
        .filter(Exists(has_a_line))
        .select_related("customer")
    )


def count_cart_items(cart: Cart | None) -> int:
    """How many units the cart holds, for the counter in the site header."""
    if cart is None:
        return 0
    counted: int = CartItem.objects.filter(cart=cart).aggregate(
        units=Coalesce(Sum("quantity"), Value(0))
    )["units"]
    return counted
