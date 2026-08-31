"""An order is a historical document: it copies what it needs and points at nothing else."""

import secrets
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _
from django_fsm import ConcurrentTransitionMixin, FSMField, transition

from catalog.models import ProductVariant
from core.models import TimestampedModel
from core.money import Money

# Crockford's base32: the digits and the letters that survive being read out over the
# phone. I, L, O and U are absent, so there is no O against 0 and no 1 against I.
_NUMBER_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def generate_order_number() -> str:
    """A number the customer quotes to support, carrying no count of orders so far.

    A sequential counter would publish the shop's turnover to anyone who places two
    orders a week apart, so the number is drawn at random. Ten characters of this
    alphabet are fifty bits; the unique constraint on the column is what actually
    decides, and a collision it refuses is a retry, not a corrupted order.
    """
    body = "".join(secrets.choice(_NUMBER_ALPHABET) for _ in range(10))
    return f"{body[:5]}-{body[5:]}"


class OrderStatus(models.TextChoices):
    # Labels rather than the ones TextChoices derives from the names, because a customer
    # reads them on the order page and the admin reads them in the change list. "Pending"
    # is also the wrong word for what it means to the shop, which is that the money has
    # not arrived yet.
    PENDING = "pending", _("Awaiting payment")
    PAID = "paid", _("Paid")
    SHIPPED = "shipped", _("Shipped")
    DELIVERED = "delivered", _("Delivered")
    CANCELLED = "cancelled", _("Cancelled")


# ConcurrentTransitionMixin adds optimistic locking on the state field: a save whose
# status has moved in the database since this instance was read is refused with
# ConcurrentTransition instead of overwriting it. Outbox delivery is at-least-once by
# ADR 0004, so a payment provider's webhook arriving twice is the designed behaviour of
# the system rather than an unlikely race, and two mark_paid calls landing together must
# end in a loud refusal the caller has to answer for, not in a silent lost update.
#
# The mixin subclasses FSMModelMixin, so it also brings the refresh_from_db that a
# protected FSM field needs; naming both bases would list the same class twice.
class Order(ConcurrentTransitionMixin, TimestampedModel):
    """What was bought, by whom, for how much and where it goes, all copied at checkout.

    Nothing here follows a foreign key to read a name, a price, an address or a phone
    number. A product renamed, a variant withdrawn, a price raised or a customer who
    moved house must all leave this document reading exactly as it did on the day it
    was placed. The only foreign keys are the ones that identify, and both are PROTECT.
    """

    number = models.CharField(max_length=11, unique=True, default=generate_order_number)
    # What makes placing an order safe to repeat. The storefront draws one of these when
    # it renders the checkout page and puts it in the form, so a double click, a retried
    # request and a second tab holding the same form all arrive carrying the same value
    # and the second of them creates nothing.
    #
    # Nullable because an order placed from anywhere else -- the admin, an import, a
    # telephone order typed in by staff -- has no form behind it and therefore no key,
    # and PostgreSQL lets a unique index hold as many nulls as it likes. The constraint
    # below is what actually refuses the duplicate; a check in Python would only hold
    # for as long as two requests never overlapped, which is the one case that matters.
    #
    # DJ001 exempts a nullable CharField that carries unique=True and cannot see that
    # the same uniqueness is declared in Meta below, where the constraint can be given
    # a name of its own instead of one derived from the table and the column.
    idempotency_key = models.CharField(  # noqa: DJ001
        max_length=64, null=True, blank=True, default=None
    )
    # PROTECT: a customer with orders is a customer with an accounting history, and
    # deleting them would take the shop's own record of the sale with them.
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="orders"
    )
    # protected=True is the other half of "no free assignment to order.status": the
    # descriptor refuses order.status = ... on a loaded instance, so the only way from
    # one state to another is one of the transition methods below.
    #
    # The graph of allowed transitions lives here and nowhere else. Unlike the stock
    # ledger's append-only rule, it is not restated as a database trigger: that rule is
    # four words of SQL that will never change, while this graph grows a state every
    # time the shop learns to do something new, and a second copy of it in plpgsql would
    # be a second definition to keep in step by hand (ADR 0010).
    status = FSMField(
        max_length=20, choices=OrderStatus.choices, default=OrderStatus.PENDING, protected=True
    )

    items_subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    shipping_cost = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    # The delivery method's name, copied at checkout the way variant_name is on
    # OrderItem, and for the same reason: shipping.ports.ShippingMethod.code is an
    # identifier the active driver assigns, and the driver behind SHIPPING_PROVIDER can
    # change (ADR 0006). A code copied here would go unreadable the day it does; the
    # name printed on the day of the order never can, because nothing looks it up again.
    shipping_method_name = models.CharField(max_length=100, default="")
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    total_price = models.DecimalField(max_digits=12, decimal_places=2)
    # Stored on the row, unlike a variant's price, which takes its currency from the
    # settings. A settings value is what the shop sells in today; an order has to keep
    # saying what it was actually paid in on the day a second currency appears.
    currency = models.CharField(max_length=3, default=settings.SHOP_CURRENCY)
    # The language LocaleMiddleware had active for the request that placed this order,
    # copied here for the same reason contact_email and recipient_name are: a
    # confirmation is written by a Celery worker, which has no request and no session to
    # read a language from, and a payment confirmation can be written days later, by
    # which time nothing about the customer's current browsing says what language they
    # checked out in. The order is the one place that memory survives.
    language = models.CharField(
        max_length=2, choices=settings.LANGUAGES, default=settings.LANGUAGE_CODE
    )
    # Set by the outbox consumers of ADR 0004 once the send has actually gone out, never
    # by anything else. Delivery is at-least-once, so the same message can reach the
    # consumer twice; the consumer's idempotency is this column, checked before sending
    # and written after, not the outbox row, which only promises the message reached the
    # broker.
    confirmation_email_sent_at = models.DateTimeField(null=True, default=None)
    admin_notification_sent_at = models.DateTimeField(null=True, default=None)
    # A column of its own rather than a reuse of the one above, for the reason the admin
    # notification has one: the two emails say different things at different moments,
    # and one of them failing must not decide whether the other was ever attempted.
    cancellation_email_sent_at = models.DateTimeField(null=True, default=None)

    # The account's address book can be edited or emptied after the order is placed, so
    # the confirmation and the courier both read these copies instead (ADR 0009's
    # reasoning applied to people rather than to products).
    contact_email = models.EmailField()
    contact_phone = models.CharField(max_length=32)
    # Separate columns rather than one blob: the delivery note prints from them, and the
    # warehouse sorts a day's orders by city and postal code.
    recipient_name = models.CharField(max_length=150)
    recipient_phone = models.CharField(max_length=32)
    country = models.CharField(max_length=2, default="UA")
    region = models.CharField(max_length=100)
    city = models.CharField(max_length=100)
    street = models.CharField(max_length=150)
    building = models.CharField(max_length=32)
    apartment = models.CharField(max_length=32, blank=True)
    postal_code = models.CharField(max_length=10)

    class Meta:
        # The account's order history and the admin list are both paginated. Without a
        # total order two orders of the same second can trade places between pages, so
        # one is repeated and another never shown.
        ordering = ["-created_at", "-id"]
        # Two rights that add and delete cannot express, because neither of them is a
        # right over the row: the status is protected (ADR 0010), so what the admin
        # actually hands somebody is an edge of the state machine, and the warehouse
        # takes a different edge from support. change_order would grant both to whoever
        # holds it and neither could then be given without the other. Plain English
        # names, for the reason core.models.SalesReport gives at greater length.
        permissions = [
            ("cancel_order", "Can cancel an order and release its stock"),
            ("fulfil_order", "Can mark an order shipped or delivered"),
        ]
        indexes = [
            # For the expiry task alone, which asks once a minute and forever for
            # pending orders older than the timeout. Partial, because that is the only
            # query that reads this column with a status filter and pending is a
            # vanishing slice of a table that grows without bound: a full index would
            # carry three years of delivered orders to answer a question that excludes
            # every one of them. Measured on 200 000 orders with 1 per cent pending --
            # parallel sequential scan over 10 615 buffers in 11.6 ms became a bitmap
            # index scan over 1 682 in 1.2 ms, and the index itself is 64 kB. Adding id
            # as a second column was measured too and changed nothing, so it is not here.
            models.Index(
                fields=["created_at"],
                condition=models.Q(status=OrderStatus.PENDING),
                name="order_pending_created_idx",
            ),
            # For the account's order history (task 4.1), which reads exactly this
            # shape on every visit: one customer, no filter beyond it on the common
            # path, ordered the same way the table already is. Not partial -- unlike
            # the index above, every order belongs to a customer and will be read this
            # way eventually, so there is no vanishing slice to restrict it to. Measured
            # on 200 000 orders with one customer holding 464 of them: the unfiltered
            # first page went from a bitmap heap scan over 93 buffers to an index-only
            # scan over 40, and the paginator's count query -- which the page also runs
            # on every visit -- from 84 to 37. A status filter alone still reaches for
            # the plain customer_id index instead, since status sits outside this one
            # and costs the same heap check either way; that plan was measured and left
            # unchanged on purpose.
            models.Index(
                fields=["customer", "-created_at", "-id"],
                name="order_customer_history_idx",
            ),
            # For the admin's sales analytics page (task 6.2), which filters on both
            # columns together and on neither of the two indexes above: it has no
            # customer, and its status set is three of the five values, not the one
            # order_pending_created_idx is partial on. Measured on 200 000 orders spread
            # over three years with a realistic status mix (about 80 per cent paid,
            # shipped or delivered) -- a 30-day window went from a parallel sequential
            # scan over 12 129 buffers in 19.2 ms to a bitmap heap scan over 3 215 in
            # 13.5 ms, with the status condition folded into the bitmap index scan
            # itself, so no row is fetched from the heap only to be filtered out.
            # created_at leads because the period is the selective half of the pair --
            # any 30-day slice of three years is a small fraction of the table, while up
            # to four of five status values can appear in the filter.
            models.Index(
                fields=["created_at", "status"],
                name="order_analytics_period_idx",
            ),
        ]
        constraints = [
            # Named rather than left to unique=True on the field, because the checkout
            # has to recognise this one refusal by name out of psycopg's diagnostics and
            # answer it with the order that already exists. A generated name would work
            # until somebody renamed the column.
            models.UniqueConstraint(
                fields=["idempotency_key"], name="order_idempotency_key_unique"
            ),
            models.CheckConstraint(
                condition=models.Q(items_subtotal__gte=0), name="order_items_subtotal_not_negative"
            ),
            models.CheckConstraint(
                condition=models.Q(shipping_cost__gte=0), name="order_shipping_cost_not_negative"
            ),
            models.CheckConstraint(
                condition=models.Q(discount_amount__gte=0), name="order_discount_not_negative"
            ),
            models.CheckConstraint(
                condition=models.Q(total_price__gte=0), name="order_total_price_not_negative"
            ),
            # The arithmetic of the money snapshot, checked inside the row where the
            # database can see all four numbers at once. That the subtotal also equals
            # the sum of the order's lines is a statement about other rows and cannot be
            # written here; a test holds that half.
            models.CheckConstraint(
                condition=models.Q(
                    total_price=models.F("items_subtotal")
                    + models.F("shipping_cost")
                    - models.F("discount_amount")
                ),
                name="order_total_matches_its_parts",
            ),
        ]

    def __str__(self) -> str:
        return self.number

    @property
    def is_awaiting_payment(self) -> bool:
        # bool(): django-fsm-2 ships no type information, so FSMField reads as Any and a
        # comparison over it does not narrow to a bool on its own.
        return bool(self.status == OrderStatus.PENDING)

    # None of the transitions has a body. What has to happen around a state change -
    # releasing a stock reservation, writing a confirmation to the outbox, asking a
    # payment provider anything - belongs to the services of stage 3, which call these
    # inside their own transaction. What lives here is only which change is legal.

    @transition(field=status, source=OrderStatus.PENDING, target=OrderStatus.PAID)
    def mark_paid(self) -> None:
        pass

    @transition(field=status, source=OrderStatus.PAID, target=OrderStatus.SHIPPED)
    def mark_shipped(self) -> None:
        pass

    @transition(field=status, source=OrderStatus.SHIPPED, target=OrderStatus.DELIVERED)
    def mark_delivered(self) -> None:
        pass

    # Shipped is deliberately not a source. Goods that have left the warehouse come
    # back as a return, which is a different process with its own stock movements and
    # its own refund; calling that a cancellation would lose the fact that something
    # was shipped and has to travel back.
    @transition(
        field=status,
        source=[OrderStatus.PENDING, OrderStatus.PAID],
        target=OrderStatus.CANCELLED,
    )
    def cancel(self) -> None:
        pass


class OrderItem(models.Model):
    """One line of the order, with enough of the catalogue copied into it to be read alone."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    # PROTECT, and the catalogue left this to the order side on purpose: a variant
    # somebody has bought is part of an accounting record and cannot be deleted. It is
    # deactivated instead, which the order does not care about.
    variant = models.ForeignKey(
        ProductVariant, on_delete=models.PROTECT, related_name="order_items"
    )
    # An IntegerField rather than a positive one, for the reason the stock ledger gives:
    # the rule then has a name a test can point at, and zero is refused with the
    # negatives instead of being the one invalid quantity the column allows.
    quantity = models.IntegerField()
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    # The snapshot. Without it a renamed product or a withdrawn variant turns a stored
    # order into a list of identifiers nobody in support can read out to a customer.
    product_name = models.CharField(max_length=200)
    variant_name = models.CharField(max_length=100)
    variant_sku = models.CharField(max_length=64)

    class Meta:
        # The delivery note and the confirmation email both print the lines in this
        # order, and a customer comparing the two must not find them shuffled.
        ordering = ["id"]
        indexes = [
            # For catalog.selectors._with_catalog_annotations's ordered_quantity, read
            # on every catalogue and search listing regardless of sort -- "popular" sorts
            # on it directly, every other sort still computes it for the row. quantity
            # is included rather than made a second key column because nothing filters
            # or orders on it; it only has to come back without a trip to the heap.
            # Measured on 200 000 orders and 500 388 items behind 20 202 products (task
            # 7.2): the plain FK index on variant_id alone answered ordered_quantity with
            # a bitmap heap scan, and a catalogue page paginated deep enough to need most
            # of the table -- offset 19 800 under the default sort -- spent 1172 ms
            # mostly fetching those heap rows. Adding quantity to the index turned that
            # scan index-only and the same page fell to 750 ms; "most popular" first page,
            # which sorts on the annotation itself and therefore evaluates it for close
            # to the whole active catalogue before the first LIMIT, fell from 738 ms to
            # 213 ms. A shallow first page under the default sort, which only evaluates
            # the annotation for the 24 rows it returns, was unaffected either way (about
            # 25 ms), which is expected: this index buys nothing where the correlated
            # subquery already runs a handful of times.
            models.Index(
                fields=["variant"], include=["quantity"], name="orderitem_variant_quantity_idx"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name="order_item_quantity_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0), name="order_item_unit_price_not_negative"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.variant_sku} x {self.quantity}"

    @property
    def line_total(self) -> Money:
        # Derived, never stored: a third number next to the quantity and the price is a
        # third number that can disagree with them. Reading it costs no query on the
        # path that matters, order.items.all(), because the related manager hands each
        # line the order it came from.
        return Money(self.unit_price, self.order.currency) * self.quantity
