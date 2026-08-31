"""Everything that changes a cart, and the one place a cart is resolved from a request.

The access rule this module exists to hold: a cart is found from the authenticated user
or from the token in the session, and from nothing else. No function here takes a cart
id or a cart token as an argument that could have come from a URL, a query string, a
form field or a header. The token is a bearer credential -- whoever presents it owns the
cart -- so a view that accepted one from the outside would let anybody name somebody
else's cart.
"""

from datetime import datetime

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.base import SessionBase
from django.db import transaction
from django.utils import translation

from cart.models import Cart, CartItem, generate_cart_token
from cart.selectors import list_abandoned_cart_candidates, map_available_quantities
from catalog.models import ProductVariant
from core.exceptions import InsufficientResource, InvariantViolation
from core.services import enqueue_message
from users.models import User

# Registered by cart.tasks under this exact name; read from here rather than typed
# again there, the same discipline orders.services keeps its own task names under, so
# that renaming the task cannot leave this call enqueuing one nothing consumes.
ABANDONED_CART_EMAIL_TASK = "cart.send_abandoned_cart_email"

# The session key the anonymous cart's token is kept under. The session is the only
# place it is ever written to; it never reaches a URL, because addresses end up in the
# Referer header, in the browser's history and in every proxy log on the way.
CART_TOKEN_SESSION_KEY = "cart_token"

_MaybeUser = User | AnonymousUser | None


class NotEnoughStock(InsufficientResource):
    """A cart line would ask for more than the warehouse currently allows.

    Carries the figure it refused on so that the page can say how many are left. The
    number belongs to the operation that read it; recovering it from a message string,
    or reading stock a second time in the view, would give an answer from a different
    moment.
    """

    def __init__(self, available: int) -> None:
        super().__init__(f"only {available} available")
        self.available = available


def get_cart(user: _MaybeUser, session: SessionBase) -> Cart | None:
    """The caller's cart, or None when they have not started one."""
    # isinstance rather than is_authenticated, and it answers the same question: an
    # AnonymousUser is not a User. request.user is a lazy proxy that forwards __class__
    # to what it wraps, so the check reads through it.
    if isinstance(user, User):
        return Cart.objects.filter(customer=user).first()
    token = session.get(CART_TOKEN_SESSION_KEY)
    if not token:
        return None
    return Cart.objects.filter(token=token, customer__isnull=True).first()


def get_or_create_cart(user: _MaybeUser, session: SessionBase) -> Cart:
    """The caller's cart, opening one and handing the session its token if there is none."""
    if isinstance(user, User):
        cart, _ = Cart.objects.get_or_create(customer=user)
        return cart
    started_earlier = get_cart(user, session)
    if started_earlier is not None:
        return started_earlier
    cart = Cart.objects.create(token=generate_cart_token())
    session[CART_TOKEN_SESSION_KEY] = cart.token
    return cart


def add_to_cart(cart: Cart, variant: ProductVariant, quantity: int) -> CartItem:
    """Add units of a variant, summing into the line that is already there.

    Refuses rather than silently trimming: a customer who asked for six and got two
    without being told will find out at checkout, which is the worst moment to learn it.
    """
    if quantity < 1:
        raise InvariantViolation("A cart line is added in units of at least one.")
    with transaction.atomic():
        lock_cart(cart)
        item = CartItem.objects.filter(cart=cart, variant=variant).first()
        already_in_cart = item.quantity if item is not None else 0
        wanted = already_in_cart + quantity
        available = _available_for(variant)
        if wanted > available:
            raise NotEnoughStock(available)
        if item is None:
            item = CartItem.objects.create(cart=cart, variant=variant, quantity=wanted)
        else:
            item.quantity = wanted
            item.save(update_fields=["quantity", "updated_at"])
        _touch(cart)
    return item


def set_cart_item_quantity(cart: Cart, variant: ProductVariant, quantity: int) -> CartItem | None:
    """Set a line to an exact quantity, returning None if the line is no longer there.

    A line missing is not a failure: it means the customer removed it in another tab,
    and repeating the update has already reached the state it asked for.

    Lowering a quantity is always allowed, even below what the warehouse can currently
    cover. A customer whose variant sold out while they were reading has to be able to
    reduce the line they are stuck with, and refusing that would leave removal as their
    only way out of it.
    """
    if quantity < 1:
        raise InvariantViolation("A cart line holds at least one unit; remove it instead.")
    with transaction.atomic():
        lock_cart(cart)
        item = CartItem.objects.filter(cart=cart, variant=variant).first()
        if item is None:
            return None
        available = _available_for(variant)
        if quantity > item.quantity and quantity > available:
            raise NotEnoughStock(available)
        item.quantity = quantity
        item.save(update_fields=["quantity", "updated_at"])
        _touch(cart)
    return item


def remove_from_cart(cart: Cart, variant: ProductVariant) -> None:
    """Drop a variant from the cart. Removing what is not there is not an error."""
    with transaction.atomic():
        lock_cart(cart)
        CartItem.objects.filter(cart=cart, variant=variant).delete()
        _touch(cart)


def clear_cart(cart: Cart) -> None:
    """Empty the cart's lines and leave the cart itself standing (ADR 0002).

    Called by the checkout once the order exists, inside the same transaction, so a
    checkout that fails anywhere leaves the customer's goods exactly where they were.
    The cart is not deleted and gains no status: what was bought is what the order now
    records, and a second cart for the same customer is refused by the database.
    """
    with transaction.atomic():
        lock_cart(cart)
        cart.items.all().delete()
        _touch(cart)


def merge_anonymous_cart(user: User, session: SessionBase) -> None:
    """Fold the session's anonymous cart into the account's cart, then retire the token.

    Called on login, where three things have to hold at once.

    Atomic: the whole fold and the deletion of the anonymous cart are one transaction,
    so a failure halfway leaves both carts exactly as they were rather than a cart
    half-merged and a customer's goods counted twice.

    Idempotent: the anonymous cart is deleted inside that same transaction, so a second
    call finds nothing to fold and adds nothing. This matters because a login can be
    replayed -- a retried request, a second tab finishing the same form.

    Race-free: the account's cart row is locked first and every other write to a cart
    takes the same lock, so two logins arriving together queue instead of interleaving.
    The second one to run sees the first one's quantities and adds to them, and finds
    the anonymous cart it was going to fold already gone if it was the same one.

    The lock order is fixed -- the account's cart, then the anonymous cart -- so two
    merges into the same account cannot deadlock against each other.
    """
    token = session.get(CART_TOKEN_SESSION_KEY)
    if not token:
        return
    with transaction.atomic():
        customer_cart = _lock_customer_cart(user)
        anonymous_cart = (
            Cart.objects.select_for_update().filter(token=token, customer__isnull=True).first()
        )
        if anonymous_cart is not None:
            _fold_into(anonymous_cart, customer_cart)
            # Both halves of "the old token no longer opens anything": the row it named
            # is gone, and the session below stops presenting it.
            anonymous_cart.delete()
    session.pop(CART_TOKEN_SESSION_KEY, None)


def delete_abandoned_anonymous_carts(older_than: datetime) -> int:
    """Delete anonymous carts untouched since `older_than`, and return how many went.

    Carts belonging to an account are never touched, whatever their age: an account's
    cart is the shop's record of what that customer meant to buy, and it is the thing
    abandoned-cart recovery is built on (ADR 0002).
    """
    _, deleted_per_model = Cart.objects.filter(
        customer__isnull=True, updated_at__lt=older_than
    ).delete()
    return deleted_per_model.get("cart.Cart", 0)


def enqueue_abandoned_cart_emails(older_than: datetime) -> int:
    """Queue one abandoned-cart message for every account cart still eligible, and count them.

    Eligibility is entirely cart.selectors.list_abandoned_cart_candidates' own: an
    account cart, still holding lines, never yet written to about it, its customer
    never having opted out, and last touched before `older_than`. Nothing here repeats
    that decision.

    Each cart gets its own outbox row in its own transaction, the same shape
    orders.services.release_expired_reservations uses for a batch of unrelated
    cancellations: one cart failing to enqueue -- a database error the retry above it
    will pick up next run -- must not roll back the messages already queued for every
    cart ahead of it.

    Two runs finding the same cart is not the failure this guards against. The consumer
    checks Cart.abandoned_email_sent_at before sending and writes it after (ADR 0004),
    so a second outbox row enqueued for a cart the first row has already been sent for
    is delivered into a no-op, the same at-least-once tolerance every other outbox
    consumer in this project already lives with. What list_abandoned_cart_candidates
    actually prevents is the ordinary case: once a cart's email is sent, it is excluded
    from every run after, forever, which is task 9.3's "one message per cart, ever."
    """
    queued_count = 0
    for cart in list_abandoned_cart_candidates(older_than):
        with transaction.atomic():
            enqueue_message(ABANDONED_CART_EMAIL_TASK, {"cart_id": cart.pk})
        queued_count += 1
    return queued_count


def _available_for(variant: ProductVariant) -> int:
    return map_available_quantities([variant.pk]).get(variant.pk, 0)


def lock_cart(cart: Cart) -> None:
    """Take the cart's row lock, which every write to its lines queues behind.

    The lock is on the cart and not on the line, because the line may not exist yet:
    two requests adding the same variant to an empty cart have no row between them to
    contend for, and both would insert. The cart row is the one thing that is always
    there to serialise on, and a cart has one customer, so nothing contends for it that
    was not going to be serialised anyway.

    Public because the checkout takes it too, and holds it for the whole of placing an
    order. Two checkouts of one cart then queue instead of interleaving, which is what
    stops a customer with two tabs open buying the same cart twice.
    """
    Cart.objects.select_for_update().get(pk=cart.pk)


def _touch(cart: Cart) -> None:
    # The retention job measures a cart's age by its own updated_at, and adding a line
    # does not write the cart row. Without this an anonymous cart being used every day
    # would still be swept away as abandoned.
    #
    # language is captured here for the same reason: this is the one moment a request is
    # actually present and LocaleMiddleware has a real answer, and it is also exactly the
    # moment the abandoned-cart email (task 9.3) measures staleness from. Stamping it on
    # every touch, not only when the cart is first created, is what keeps it honest for a
    # returning customer who now reads the site in a different language than they did
    # last time -- the email has to speak whichever one they were last actually looking
    # at, not whichever one happened to be active when the cart was opened.
    cart.language = translation.get_language() or settings.LANGUAGE_CODE
    cart.save(update_fields=["updated_at", "language"])


def _lock_customer_cart(user: User) -> Cart:
    Cart.objects.get_or_create(customer=user)
    # Read again under the lock. What get_or_create returned is a fact about a moment
    # that has already passed; the row has to be held before anything is decided from it.
    return Cart.objects.select_for_update().get(customer=user)


def _fold_into(source: Cart, target: Cart) -> None:
    source_items = list(source.items.all())
    if not source_items:
        return
    variant_ids = [item.variant_id for item in source_items]
    available = map_available_quantities(variant_ids)
    target_items = {
        item.variant_id: item for item in target.items.filter(variant_id__in=variant_ids)
    }
    for source_item in source_items:
        target_item = target_items.get(source_item.variant_id)
        already_in_cart = target_item.quantity if target_item is not None else 0
        quantity = _merged_quantity(
            already_in_cart, source_item.quantity, available.get(source_item.variant_id, 0)
        )
        if target_item is None:
            CartItem.objects.create(
                cart=target, variant_id=source_item.variant_id, quantity=quantity
            )
        elif quantity != target_item.quantity:
            target_item.quantity = quantity
            target_item.save(update_fields=["quantity", "updated_at"])
    _touch(target)


def _merged_quantity(already_in_cart: int, incoming: int, available: int) -> int:
    """The summed quantity, clamped to stock but never destructively (ADR 0002).

    Clamping may bring the sum down to what the warehouse can cover, and there it stops.
    It never goes below what the account's cart already held -- a login is not the
    moment to quietly take goods out of a cart the customer put them in -- and never to
    zero, because a line that cannot be filled today is shown as unavailable and decided
    at checkout, while a deleted line is a decision made silently on the customer's
    behalf.
    """
    return max(min(already_in_cart + incoming, available), already_in_cart, 1)
