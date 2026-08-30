"""Read queries over orders, and the one read the checkout form starts from."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, NamedTuple

from django.conf import settings
from django.db.models import Avg, Count, DecimalField, ExpressionWrapper, F, QuerySet, Sum
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from catalog.models import Product
from core.money import Money
from orders.models import Order, OrderStatus
from users.models import User


def list_customer_orders(customer: User) -> QuerySet[Order]:
    """One customer's orders, newest first, with the item count the history row shows.

    Scoped by customer in the query itself, the same as get_customer_order: there is no
    version of this that reads across customers and narrows afterwards.

    item_count is a Count annotation rather than a prefetch of the lines themselves: the
    history never prints a line, only how many there are, and a JOIN answered in the one
    query that already reads the page keeps the query count flat as an order collects
    more items, instead of adding a second query for every row on the page.

    The ordering is restated here even though it repeats Order.Meta.ordering, because
    Count's GROUP BY turns off Django's own default-ordering detection (QuerySet.ordered
    reads query.group_by before it trusts Meta), and a paginator that believes its
    queryset is unordered warns on every page. Meta's own ordering is what actually
    runs either way; naming it again just keeps that guarantee visible to whoever cuts
    a page out of this queryset next, not only correct by coincidence of what
    default_ordering happens to still do under a GROUP BY.
    """
    return (
        Order.objects.filter(customer=customer)
        .annotate(item_count=Count("items"))
        .order_by("-created_at", "-id")
    )


def get_customer_order(customer: User, number: str) -> Order | None:
    """One customer's order by its number, with the lines the page prints.

    Scoped by customer in the query rather than checked afterwards, so there is no
    version of this that reads somebody else's order first and decides later.

    The lines carry their own copies of the product name, the variant name and the SKU,
    so nothing here joins the catalogue: the page renders an order placed years ago the
    same way whatever has happened to the shelf since.
    """
    return Order.objects.filter(customer=customer, number=number).prefetch_related("items").first()


def checkout_initial(customer: User) -> dict[str, Any]:
    """What the checkout form is filled in with before the customer types anything.

    The address book is read for its first entry, which Address.Meta.ordering makes the
    default one when there is a default. Nothing is copied by reference: what the order
    keeps is what the customer confirms on the form, so an address edited afterwards
    cannot change an order that has already been placed.
    """
    initial: dict[str, Any] = {
        "contact_email": customer.email,
        "contact_phone": customer.phone,
        "recipient_name": f"{customer.first_name} {customer.last_name}".strip(),
        "recipient_phone": customer.phone,
    }
    address = customer.addresses.first()
    if address is None:
        return initial
    return initial | {
        "recipient_name": address.recipient_name,
        "recipient_phone": address.recipient_phone,
        "contact_phone": customer.phone or address.recipient_phone,
        "region": address.region,
        "city": address.city,
        "street": address.street,
        "building": address.building,
        "apartment": address.apartment,
        "postal_code": address.postal_code,
    }


# The one place that says which statuses are a sale, for the admin's analytics page
# (task 6.2). PENDING is money that has not arrived yet and CANCELLED gave it back
# (ADR 0012), so neither counts as revenue. A status the shop adds later -- a return, a
# payment on account -- changes what a sale is in one place instead of in every figure
# below that has to agree with the others.
REVENUE_ORDER_STATUSES = frozenset({OrderStatus.PAID, OrderStatus.SHIPPED, OrderStatus.DELIVERED})

TOP_PRODUCTS_LIMIT = 10


class AnalyticsSummary(NamedTuple):
    revenue: Decimal
    order_count: int
    average_order_value: Decimal


class DailyOrderFigures(NamedTuple):
    day: date
    order_count: int
    revenue: Decimal


def _day_bounds(date_from: date, date_to: date) -> tuple[datetime, datetime]:
    """A half-open range on created_at covering both days, inclusive.

    Written as two comparisons against the timestamp column itself rather than
    created_at__date__range: the __date lookup wraps every row in a cast before
    comparing it, which a plain B-tree index on created_at cannot use to seek past
    non-matching rows. Comparing against the boundaries keeps the predicate sargable --
    see order_analytics_period_idx on Order.Meta and the EXPLAIN output in the pull
    request that added it.
    """
    start = timezone.make_aware(datetime.combine(date_from, time.min))
    end = timezone.make_aware(datetime.combine(date_to, time.min)) + timedelta(days=1)
    return start, end


def _orders_in_period(date_from: date, date_to: date) -> QuerySet[Order]:
    """Orders that count as a sale (REVENUE_ORDER_STATUSES), placed within the period."""
    start, end = _day_bounds(date_from, date_to)
    return Order.objects.filter(
        status__in=REVENUE_ORDER_STATUSES, created_at__gte=start, created_at__lt=end
    )


def get_analytics_summary(date_from: date, date_to: date) -> AnalyticsSummary:
    """Revenue, order count and average order value over one period, in one query.

    Postgres's avg(numeric) carries more scale than the currency's two decimal places,
    so the average is rounded once, by passing it through Money -- core.money._to_cents
    is the only place a monetary amount is rounded in this codebase, and reusing it here
    is what keeps that true rather than adding a second quantize call that could one day
    round differently.
    """
    aggregates = _orders_in_period(date_from, date_to).aggregate(
        revenue=Coalesce(Sum("total_price"), Decimal("0.00")),
        order_count=Count("id"),
        average_order_value=Avg("total_price"),
    )
    average = aggregates["average_order_value"]
    rounded_average = (
        Money(average, settings.SHOP_CURRENCY).amount if average is not None else Decimal("0.00")
    )
    return AnalyticsSummary(
        revenue=aggregates["revenue"],
        order_count=aggregates["order_count"],
        average_order_value=rounded_average,
    )


def list_top_products(
    date_from: date, date_to: date, limit: int = TOP_PRODUCTS_LIMIT
) -> QuerySet[Product]:
    """The best-selling products over a period, most revenue first.

    Grouped by variant__product, not by OrderItem's own product_name/variant_name/
    variant_sku snapshot columns. Those three exist to print an order the way the
    customer saw it on the day they placed it, which is not this question: a restocking
    decision is about the product in the catalogue now, and OrderItem.variant is PROTECT
    (ADR 0009), so the join below always finds it even for a variant since deactivated.
    """
    start, end = _day_bounds(date_from, date_to)
    line_revenue = ExpressionWrapper(
        F("variants__order_items__quantity") * F("variants__order_items__unit_price"),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )
    products: QuerySet[Product] = (
        Product.objects.filter(
            variants__order_items__order__status__in=REVENUE_ORDER_STATUSES,
            variants__order_items__order__created_at__gte=start,
            variants__order_items__order__created_at__lt=end,
        )
        .annotate(
            quantity_sold=Sum("variants__order_items__quantity"),
            revenue=Sum(line_revenue),
        )
        .order_by("-revenue", "-quantity_sold", "id")[:limit]
    )
    return products


def list_daily_order_figures(date_from: date, date_to: date) -> list[DailyOrderFigures]:
    """One row per calendar day of the period, orders placed and revenue earned.

    TruncDate groups every day of the period in the one query below; a day the query
    has no row for is filled in with zero afterwards, so the table (and the bar beside
    each row) has no gaps. That fill is a walk over the period's own length, the same
    as the admin registry guard's seeding loops -- not a second trip to the database and
    not a sum computed by hand over the orders themselves.
    """
    by_day = {
        row["day"]: row
        for row in (
            _orders_in_period(date_from, date_to)
            .annotate(day=TruncDate("created_at"))
            .values("day")
            .annotate(
                order_count=Count("id"), revenue=Coalesce(Sum("total_price"), Decimal("0.00"))
            )
        )
    }
    figures = []
    day = date_from
    while day <= date_to:
        row = by_day.get(day)
        figures.append(
            DailyOrderFigures(
                day=day,
                order_count=row["order_count"] if row else 0,
                revenue=row["revenue"] if row else Decimal("0.00"),
            )
        )
        day += timedelta(days=1)
    return figures
