"""The cart lives in the database; the session only carries a token to it (ADR 0002)."""

import secrets

from django.conf import settings
from django.db import models

from catalog.models import ProductVariant
from core.models import TimestampedModel

# 32 bytes from the system CSPRNG, urlsafe-encoded to 43 characters. The token is not an
# identifier that happens to be hard to guess, it is the whole of an anonymous
# customer's claim on their cart: whoever holds it holds the cart. A counter, a hash of
# the session key or anything derived from data the browser already sends would make
# that claim guessable from the outside.
CART_TOKEN_BYTES = 32


def generate_cart_token() -> str:
    return secrets.token_urlsafe(CART_TOKEN_BYTES)


class Cart(TimestampedModel):
    """One customer's current intention to buy, owned either by an account or by a token.

    It holds no prices. A cart shows what a variant costs right now, and the copy that
    turns a price into a promise is taken by the order at checkout (orders.OrderItem).
    It reserves no stock either: a reservation is made under a row lock at checkout and
    nowhere else (ADR 0003), so putting something in a cart takes it from nobody.
    """

    # Nullable on both sides, and Meta below refuses a row that fills in neither or
    # both. A cart owned by an account has no token to leak; a cart owned by a token
    # belongs to whoever presents it.
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="carts",
        null=True,
        blank=True,
        # The unique constraint below is a partial index on this same column, and
        # customer_id = <id> implies customer_id IS NOT NULL, so the planner answers
        # every lookup on it from there. Django's own index for the key would be a
        # second copy maintained on every cart write for no query of its own.
        db_index=False,
    )
    token = models.CharField(max_length=64, unique=True, null=True, blank=True, default=None)

    class Meta:
        indexes = [
            # The retention job reads anonymous carts older than the window and nothing
            # else, so the index carries the same condition. Carts belonging to accounts
            # are never deleted and have no business enlarging an index that only serves
            # a query which excludes them.
            models.Index(
                fields=["updated_at"],
                condition=models.Q(customer__isnull=True),
                name="cart_anonymous_stale_idx",
            ),
        ]
        constraints = [
            # One account, one cart, decided by the database. A check in the service
            # layer would hold only for as long as every write path remembered it, and
            # two carts for one customer means half a customer's goods silently missing
            # from checkout.
            models.UniqueConstraint(
                fields=["customer"],
                condition=models.Q(customer__isnull=False),
                name="one_cart_per_customer",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(customer__isnull=False, token__isnull=True)
                    | models.Q(customer__isnull=True, token__isnull=False)
                ),
                name="cart_has_exactly_one_owner",
            ),
        ]

    def __str__(self) -> str:
        return f"cart of {self.customer}" if self.customer_id else f"anonymous cart {self.pk}"


class CartItem(TimestampedModel):
    """One variant a customer means to buy, and how many of it."""

    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name="items")
    # The variant, because the variant is the sellable unit (ADR 0009). CASCADE and not
    # PROTECT: a cart is an intention, not a record, so a variant withdrawn from the
    # catalogue takes its cart lines with it. The order side is what keeps the history.
    variant = models.ForeignKey(ProductVariant, on_delete=models.CASCADE, related_name="cart_items")
    # An IntegerField rather than a positive one, for the reason inventory and orders
    # give: the rule then has a name a failing test can point at, and zero is refused
    # along with the negatives instead of being the one invalid quantity the column lets
    # through.
    quantity = models.IntegerField()

    class Meta:
        # A total order, so that the cart page, the panel htmx swaps back in and the
        # checkout summary all list the same lines in the same sequence.
        ordering = ["id"]
        constraints = [
            # The same variant added twice is one line with a larger quantity. Stated
            # here so that a second line cannot exist at all: two lines for one variant
            # would show a customer their goods twice and let a checkout reserve for
            # one of them and forget the other.
            models.UniqueConstraint(fields=["cart", "variant"], name="one_cart_line_per_variant"),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name="cart_item_quantity_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.variant.sku} x {self.quantity}"
