"""Business operations over an order. Where the lifecycle decides, and stock obeys.

The dependency between this module and `inventory` runs one way only: an order reaches
for the warehouse, the warehouse never reaches back. `inventory.services` offers two
primitives over a set of lines -- reserve them, release them -- and knows nothing about
who is asking or why. Deciding that an unpaid order has run out of time, and that its
reservation is therefore to be given back, is a rule about the life of an order, so it
is written here. That is the same boundary ADR 0003 draws when it refuses a foreign key
from a stock movement to an order.

The cart is read the same way round: checkout takes a cart and empties it, and nothing
in `cart` knows that orders exist.

`promotions` is the one module that does not follow that shape, and it is worth saying
why rather than leaving a reader to find out. A redemption row carries the order it was
spent on, so `promotions.models` points at `orders.models`; and a discount has to be
priced inside the transaction that places the order, so this module calls
`promotions.services` rather than announcing anything to it. That could not be an outbox
message the way the refund of ADR 0012 is: a message cannot hand back a number the order
needs before it exists. There is no import cycle -- `orders.models` imports nothing from
`promotions` and never will -- and the two halves meet in different layers on purpose.

Every lock this module takes, in the order it takes them: the cart row (checkout) or the
order row (cancellation), then the discount code row, then the stock rows by ascending
variant id. Nothing here takes any two of them the other way round, and nothing new
should.
"""

import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

import psycopg
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import translation
from django_fsm import ConcurrentTransition

from cart.models import Cart, CartItem
from cart.selectors import list_cart_items
from cart.services import clear_cart, lock_cart
from core.exceptions import DomainError
from core.money import Money
from core.services import enqueue_message
from inventory.services import release_reservation, reserve_stock
from orders.models import Order, OrderItem, OrderStatus, generate_order_number
from promotions.services import (
    DiscountClaim,
    claim_discount,
    record_redemption,
    release_redemption,
)
from shipping.ports import ShippingAddress, ShippingLine, ShippingMethod
from shipping.services import get_shipping_provider
from users.models import User

# The constraint that says one idempotency key places one order. Recognised by name out
# of the driver's diagnostics below, so that catching a repeated checkout cannot quietly
# start catching a collision of order numbers.
IDEMPOTENCY_CONSTRAINT = "order_idempotency_key_unique"

# Registered by orders.tasks under these exact names; read from here rather than typed
# again there, so that renaming a task cannot leave the enqueue call naming the old one.
ORDER_CONFIRMATION_TASK = "orders.send_order_confirmation"
ADMIN_ORDER_NOTIFICATION_TASK = "orders.send_admin_order_notification"
ORDER_CANCELLATION_TASK = "orders.send_order_cancellation"

# Registered by payments.tasks, which imports this name rather than typing it again.
# The message is the whole of the contract between the two modules: a cancelled order
# owes its customer their money back, and `orders` says so without knowing that payments
# exist -- ADR 0006 keeps that dependency running one way, and an outbox row named by a
# string is what lets it (ADR 0004).
REFUND_CANCELLED_ORDER_TASK = "payments.refund_cancelled_order"

# The two answers to "from which statuses may this caller cancel". Cancelling is legal
# from pending and from paid (ADR 0010), but not every caller may do both: a customer
# takes back a checkout nobody has paid for, and the timeout reclaims one, while only
# the shop decides that money already received is going back. Named for the states they
# hold rather than for the callers, because the timeout and the customer share one.
#
# Shipped is in neither, and that is the ADR's decision rather than this module's: goods
# that have left the warehouse come back as a return, with its own stock movements.
CANCELLABLE_WHILE_UNPAID = frozenset({OrderStatus.PENDING})
CANCELLABLE_UNTIL_SHIPPED = frozenset({OrderStatus.PENDING, OrderStatus.PAID})

# Thirty-two bytes from the system CSPRNG, urlsafe-encoded. The key travels in a form
# field and comes back from the browser, so it has to be unguessable and not merely
# unique: whoever presents one is claiming the answer to the checkout that drew it.
IDEMPOTENCY_KEY_BYTES = 32


@dataclass(frozen=True)
class DeliveryDetails:
    """Where the order goes and who to reach about it, exactly as the customer typed it.

    A value object rather than ten arguments, and deliberately neither a form nor a
    half-built model: the storefront calls this service today and the REST API of stage
    5 will call the same one, and neither should have to know the shape of the other's
    input.
    """

    contact_email: str
    contact_phone: str
    recipient_name: str
    recipient_phone: str
    region: str
    city: str
    street: str
    building: str
    apartment: str
    postal_code: str


class CheckoutRefused(DomainError):
    """The shop declined to place this order, and the customer can be told why.

    Every subclass is an ordinary answer rather than a failure: the cart is empty, the
    goods are gone from the catalogue, the form has already been used. The warehouse
    raises its own, InsufficientStock, which cannot descend from this one without
    inventory importing orders -- the dependency this module refuses to close.
    """


class EmptyCart(CheckoutRefused):
    """There is nothing to order. An empty cart is legal, so this is not an invariant."""


class VariantNoLongerSold(CheckoutRefused):
    """A line held a variant withdrawn from the catalogue while it sat in the cart.

    Carries the names the page has to print: the customer is looking at several lines
    and has to be told which one of them to take out.
    """

    def __init__(self, variant_sku: str, product_name: str, variant_name: str) -> None:
        super().__init__(f"{variant_sku} is no longer sold")
        self.variant_sku = variant_sku
        self.product_name = product_name
        self.variant_name = variant_name


class IdempotencyKeyRejected(CheckoutRefused):
    """The key on the form has already placed an order, and that order is somebody else's.

    Refusing is the whole point. Handing back the order a key names would turn a guessed
    or overheard key into a way of reading another customer's address and shopping, and
    an order this caller did not place is never an answer to their request.
    """


def new_idempotency_key() -> str:
    """The value the checkout page draws once per rendering and hides in its form."""
    return secrets.token_urlsafe(IDEMPOTENCY_KEY_BYTES)


def place_order(
    *,
    cart: Cart | None,
    customer: User,
    delivery: DeliveryDetails,
    idempotency_key: str,
    shipping_method_code: str,
    discount_code: str = "",
) -> Order:
    """Turn a cart into an order, or change nothing whatsoever.

    One transaction covers the reservation, the order, its lines and the emptying of the
    cart. A checkout that cannot reserve everything it needs leaves no order, no stock
    movement and a cart the customer still has.

    Placing an order is safe to repeat. One key posted twice -- a double click, a
    retried request, a second tab holding the same form -- gives back the order the
    first of them placed rather than placing a second, and a key that names somebody
    else's order is refused instead of answered.

    shipping_method_code names one of shipping.services.get_shipping_provider()'s
    methods; its cost is computed here, from the cart and the delivery address this
    call was given, and never taken from a caller's own figure -- a checkout page shows
    a preview of the same computation, not a number the order later has to trust. The
    discount is the same story: discount_code is what the customer typed, an empty
    string is no code at all, and what it is worth is decided here rather than carried.

    Raises EmptyCart, VariantNoLongerSold, IdempotencyKeyRejected, InsufficientStock
    from the warehouse naming the line it could not meet, shipping.ports'
    UnknownShippingMethod or AddressNotServiceable for a method this address cannot use,
    and promotions.services' DiscountRefused subclasses for a code that cannot be spent.
    """
    try:
        with transaction.atomic():
            return _place_order_once(
                cart, customer, delivery, idempotency_key, shipping_method_code, discount_code
            )
    except IntegrityError as refusal:
        if _refused_by(refusal) != IDEMPOTENCY_CONSTRAINT:
            raise
        # The database's own half of the guarantee, and the half that holds for callers
        # which never touched the cart lock below: two requests carrying one key against
        # two different carts. The loser's insert waits on the unique index, is refused
        # the moment the winner commits, and everything it had done -- its reservation
        # included -- goes down with the transaction unwinding around this line.
        #
        # The redemption the loser wrote goes down with it, so a retry that reaches
        # this line has spent the code once between the two attempts rather than twice.
        #
        # get() rather than first(): the constraint refuses a duplicate only of a row
        # that has committed, so the row is there. Its absence would be a defect worth
        # seeing rather than a case worth handling.
        return _owned_by(Order.objects.get(idempotency_key=idempotency_key), customer)


def cancel_unpaid_order(order_id: int) -> bool:
    """A customer taking back their own order, and only while nobody has paid for it.

    True if this call is the one that cancelled it. False is an ordinary answer and not
    a failure: the order was already cancelled, the payment landed first, or it has
    shipped. A customer who clicks twice gets one cancellation and one release of stock,
    and the second click is told nothing went wrong.
    """
    return _cancel_and_release(
        order_id, cancellable_from=CANCELLABLE_WHILE_UNPAID, reason="cancelled by the customer"
    )


def cancel_order(order_id: int) -> bool:
    """The shop cancelling an order, paid or not, and sending the money back if it was.

    True if this call is the one that cancelled it. The refund is not made here: it is
    written to the outbox in the same transaction and carried out by whoever consumes
    that message, because asking a gateway for anything means an HTTP round trip and
    this transaction is holding the order row and every stock row the order touches.
    """
    return _cancel_and_release(
        order_id, cancellable_from=CANCELLABLE_UNTIL_SHIPPED, reason="cancelled by the shop"
    )


def release_expired_reservations(placed_before: datetime) -> int:
    """Cancel orders left unpaid since `placed_before`, give their stock back, count them.

    An order nobody paid for holds goods no other customer can buy, so the shop takes
    the reservation back and lets the order go. Only pending orders are touched: a paid,
    shipped or delivered order is not an abandoned checkout, and a cancelled one has
    given its stock back already.
    """
    expired_order_ids = list(
        Order.objects.filter(status=OrderStatus.PENDING, created_at__lt=placed_before).values_list(
            "pk", flat=True
        )
    )
    cancelled_count = 0
    for order_id in expired_order_ids:
        if _cancel_and_release(
            order_id, cancellable_from=CANCELLABLE_WHILE_UNPAID, reason="reservation timed out"
        ):
            cancelled_count += 1
    return cancelled_count


def _place_order_once(
    cart: Cart | None,
    customer: User,
    delivery: DeliveryDetails,
    idempotency_key: str,
    shipping_method_code: str,
    discount_code: str,
) -> Order:
    if cart is None:
        raise EmptyCart("A customer who has never opened a cart has nothing to order.")
    # Taken first and held until this transaction ends. Every write to a cart queues
    # behind this row, so one customer checking out twice at once is serialised here
    # instead of both attempts reading the same lines and buying them twice. It is also
    # the outermost lock of the checkout -- cart row, then discount code, then stock
    # rows -- and nothing else in the project takes any two of them the other way round.
    lock_cart(cart)
    # Inside the lock, so the answer cannot change under it. This is what a repeated
    # submission actually meets: the first one has committed, its order is here, and the
    # cart it emptied would otherwise make the second look like an empty cart rather
    # than like the finished checkout it is.
    placed_already = Order.objects.filter(idempotency_key=idempotency_key).first()
    if placed_already is not None:
        return _owned_by(placed_already, customer)

    # The cart page's own query, minus the photographs it prefetches for a page this is
    # not. Everything else it does -- the variant, the product and the price joined on,
    # the stock figure annotated -- is what the order needs to copy, and having one
    # definition of "the cart's lines" is worth more than the query saved here.
    lines = list(list_cart_items(cart).prefetch_related(None))
    if not lines:
        raise EmptyCart("There is nothing in the cart to order.")
    for line in lines:
        if not line.variant.is_active:
            raise VariantNoLongerSold(
                line.variant.sku, line.variant.product.name, line.variant.name
            )

    items_subtotal = _subtotal_of(lines)
    # Computed before the stock is touched: an address a shipping method cannot reach
    # is a reason to stop, not a reason to reserve goods first and unwind after.
    shipping_method, shipping_cost = _quote_shipping(shipping_method_code, lines, delivery)
    # Also before the stock, and for a second reason on top of that one. claim_discount
    # takes the code's row lock, and this shop takes its locks in one order -- the cart
    # row this checkout already holds, then the discount code, then the stock rows by
    # ascending variant id. A cancellation running at the same moment takes the same
    # three kinds in the same order, starting from the order row instead of the cart,
    # so no two transactions can ever hold a pair of them the other way round.
    claim = _claim_discount(discount_code, customer, items_subtotal)
    discount = claim.amount if claim is not None else Money(Decimal("0"), items_subtotal.currency)
    total_price = items_subtotal + shipping_cost - discount
    # Drawn here rather than left to the column default, because the stock movements are
    # written before the row exists and have to name the order they belong to. A
    # movement holds no foreign key to an order (ADR 0003), so this note is the only
    # thread leading from the ledger back to the sale that caused it.
    number = generate_order_number()
    reserve_stock([(line.variant, line.quantity) for line in lines], note=f"order {number}")
    order = Order.objects.create(
        number=number,
        idempotency_key=idempotency_key,
        customer=customer,
        items_subtotal=items_subtotal.amount,
        shipping_cost=shipping_cost.amount,
        shipping_method_name=shipping_method.name,
        discount_amount=discount.amount,
        total_price=total_price.amount,
        contact_email=delivery.contact_email,
        contact_phone=delivery.contact_phone,
        recipient_name=delivery.recipient_name,
        recipient_phone=delivery.recipient_phone,
        region=delivery.region,
        city=delivery.city,
        street=delivery.street,
        building=delivery.building,
        apartment=delivery.apartment,
        postal_code=delivery.postal_code,
        # The language LocaleMiddleware set for this request, copied the same way the
        # address is: a confirmation email is written by a Celery worker with no
        # request of its own, sometimes days later for a payment confirmation, and the
        # order is the only place that still remembers what language the customer was
        # reading the site in.
        language=translation.get_language() or settings.LANGUAGE_CODE,
    )
    OrderItem.objects.bulk_create(
        [
            OrderItem(
                order=order,
                variant=line.variant,
                quantity=line.quantity,
                unit_price=line.variant.price,
                # The copy that lets the order be read on its own years later, taken at
                # the names and the price in force at this moment. Nothing renders an
                # order by following these foreign keys back to the catalogue.
                product_name=line.variant.product.name,
                variant_name=line.variant.name,
                variant_sku=line.variant.sku,
            )
            for line in lines
        ]
    )
    if claim is not None:
        # After the order, because the redemption names it, and still inside the lock
        # claim_discount took: nothing else can have counted this code in between.
        record_redemption(claim, order)
    clear_cart(cart)
    # Written in the same transaction as the order (ADR 0004): if anything above this
    # line rolls back, so does the message, and neither email is ever queued for an
    # order that does not exist. If it commits, both are delivered even if Redis was
    # unreachable at this exact moment.
    enqueue_message(ORDER_CONFIRMATION_TASK, {"order_id": order.pk})
    enqueue_message(ADMIN_ORDER_NOTIFICATION_TASK, {"order_id": order.pk})
    return order


def _claim_discount(
    discount_code: str, customer: User, items_subtotal: Money
) -> DiscountClaim | None:
    """The code held under its row lock and priced, or None when no code was typed.

    The discount comes off the items subtotal and never off the delivery: making
    shipping free is a second policy, and nobody has decided it (promotions.services
    carries the same rule from the other side, in DiscountExceedsOrder).
    """
    if not discount_code.strip():
        return None
    return claim_discount(code=discount_code, customer=customer, items_subtotal=items_subtotal)


def _subtotal_of(lines: Sequence[CartItem]) -> Money:
    subtotal = Money(Decimal("0"), settings.SHOP_CURRENCY)
    for line in lines:
        subtotal = subtotal + line.variant.price_money * line.quantity
    return subtotal


def _quote_shipping(
    method_code: str, lines: Sequence[CartItem], delivery: DeliveryDetails
) -> tuple[ShippingMethod, Money]:
    """The chosen method and its price, computed fresh from this cart and this address.

    Never the figure a form carried: a checkout page can only show a preview of this
    same call, so a customer's browser has no number of its own to disagree with it.
    """
    provider = get_shipping_provider()
    address = ShippingAddress(
        # The storefront collects no country (3.3's decision, unchanged here): the shop
        # ships within Ukraine only, so every address checkout builds is one.
        country="UA",
        region=delivery.region,
        city=delivery.city,
        street=delivery.street,
        building=delivery.building,
        postal_code=delivery.postal_code,
    )
    shipping_lines = [
        ShippingLine(quantity=line.quantity, unit_price=line.variant.price_money) for line in lines
    ]
    cost = provider.quote(method_code, lines=shipping_lines, address=address)
    method = next(method for method in provider.list_methods() if method.code == method_code)
    return method, cost


def _owned_by(order: Order, customer: User) -> Order:
    if order.customer_id != customer.pk:
        raise IdempotencyKeyRejected("That checkout form does not belong to this account.")
    return order


def _refused_by(error: IntegrityError) -> str | None:
    """The constraint PostgreSQL named when it refused a write, if it named one.

    Read out of the driver's diagnostics rather than matched in the message text, so
    that catching a repeated checkout cannot quietly start catching a collision of order
    numbers. The same three lines as inventory.services._refused_by and deliberately not
    shared with them: the two would need somewhere neutral to live, and a utility module
    holding one function is the worse of the two trades.
    """
    cause = error.__cause__
    return cause.diag.constraint_name if isinstance(cause, psycopg.Error) else None


def _cancel_and_release(order_id: int, *, cancellable_from: frozenset[str], reason: str) -> bool:
    """Cancel one order and release its lines, or report that somebody else got there first.

    The one place an order is cancelled, whoever asked. Three callers reach it -- the
    customer, the shop, and the timeout that reclaims stock nobody paid for -- and they
    differ in exactly two things: which statuses they may cancel from, and what the
    ledger is told about why the goods came back. Everything below that is the same for
    all three, and having one copy of it is what makes "the reservation is released
    exactly once" a statement about one function rather than about three.
    """
    try:
        with transaction.atomic():
            order = Order.objects.get(pk=order_id)
            # Read inside the transaction rather than trusted from the query that
            # selected it: an order can be paid in between, and a paid order is not
            # an expired checkout. It is also what makes a customer's second click, and
            # a cancellation of something already shipped, an answer rather than a
            # TransitionNotAllowed out of the state machine below.
            if order.status not in cancellable_from:
                return False
            # Read before the transition, which is what moves it. Whether money has to
            # go back is decided by the status this order was actually in, not by the
            # one it is about to be in.
            was_paid = order.status == OrderStatus.PAID
            # The status change goes first and the stock second, and that order is the
            # whole of the idempotency. ConcurrentTransitionMixin puts the status this
            # instance was read with into the WHERE clause of the update, so a second
            # canceller queues on this row, matches nothing once this one commits, and
            # raises below having released no stock at all. It is also one consistent
            # lock order -- the order row first, its stock rows after -- which is what
            # keeps a cancelling customer and this task off each other's deadlock.
            order.cancel()
            order.save(update_fields=["status", "updated_at"])
            # Between the transition and the stock, which is where the lock order this
            # project keeps puts it: the order row is already held, and every stock row
            # is still to come. A cancelling customer and a checkout spending the same
            # code therefore queue on that code rather than deadlock across it.
            #
            # Whatever ended the order, the customer did not receive the goods, so the
            # code was not spent and the use goes back on the shelf with them.
            release_redemption(order.pk)
            release_reservation(
                [(item.variant, item.quantity) for item in order.items.select_related("variant")],
                note=f"{reason}, order {order.number}",
            )
            # Both written in the same transaction as the transition and the release
            # (ADR 0004). The loser of a race never reaches this line, so a cancellation
            # that changed nothing queues nothing: one cancellation, one email, and at
            # most one request to the gateway to send the money back.
            enqueue_message(ORDER_CANCELLATION_TASK, {"order_id": order.pk})
            if was_paid:
                enqueue_message(REFUND_CANCELLED_ORDER_TASK, {"order_id": order.pk})
    except ConcurrentTransition:
        # The customer cancelled it, or a payment landed, while this was running. Their
        # transition is the one that stands, and this one has changed nothing.
        return False
    return True
