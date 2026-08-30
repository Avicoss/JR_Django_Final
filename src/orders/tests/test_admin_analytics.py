"""The admin's sales analytics page (task 6.2).

Every figure the page shows is computed in orders.selectors, already aggregated by the
database; nothing here re-derives a number by summing orders in Python -- these tests
only check that the number the page prints is the number the data says, and that the
page keeps asking the database for it in a fixed number of queries as the data grows.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from catalog.tests.factories import ProductFactory, ProductVariantFactory
from orders.models import Order, OrderStatus
from orders.selectors import (
    AnalyticsSummary,
    DailyOrderFigures,
    get_analytics_summary,
    list_daily_order_figures,
    list_top_products,
)
from orders.tests.factories import OrderFactory, OrderItemFactory
from users.models import User
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

ANALYTICS_URL = "/admin/analytics/"


def an_administrator() -> Client:
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(staff)
    return client


def placed_on(order: Order, day: date) -> None:
    # .update() writes the column directly, unlike .save(), which auto_now_add would
    # otherwise refuse to let this test override.
    Order.objects.filter(pk=order.pk).update(
        created_at=timezone.make_aware(datetime.combine(day, time(12, 0)))
    )


def an_order(status: str, day: date, total: Decimal) -> Order:
    order = OrderFactory.create(
        status=status,
        items_subtotal=total,
        shipping_cost=Decimal("0.00"),
        discount_amount=Decimal("0.00"),
        total_price=total,
    )
    placed_on(order, day)
    return order


def test_the_summary_counts_paid_shipped_and_delivered_and_nothing_else() -> None:
    today = timezone.localdate()
    an_order(OrderStatus.PAID, today, Decimal("1000.00"))
    an_order(OrderStatus.SHIPPED, today, Decimal("2000.00"))
    an_order(OrderStatus.DELIVERED, today, Decimal("3000.00"))
    an_order(OrderStatus.PENDING, today, Decimal("500.00"))
    an_order(OrderStatus.CANCELLED, today, Decimal("999.00"))

    summary = get_analytics_summary(today, today)

    assert summary.revenue == Decimal("6000.00")
    assert summary.order_count == 3
    assert summary.average_order_value == Decimal("2000.00")


def test_the_average_rounds_half_up_not_half_even() -> None:
    """10.00 and 10.01 average to exactly 10.005 -- half up rounds to 10.01, half even
    (Python's own default) would round to 10.00, since the preceding digit is even."""
    today = timezone.localdate()
    an_order(OrderStatus.PAID, today, Decimal("10.00"))
    an_order(OrderStatus.PAID, today, Decimal("10.01"))

    summary = get_analytics_summary(today, today)

    assert summary.average_order_value == Decimal("10.01")
    assert isinstance(summary.average_order_value, Decimal)


def test_an_empty_period_gives_zero_everywhere_not_none() -> None:
    today = timezone.localdate()

    summary = get_analytics_summary(today, today)

    assert summary == AnalyticsSummary(
        revenue=Decimal("0.00"), order_count=0, average_order_value=Decimal("0.00")
    )
    assert list(list_top_products(today, today)) == []
    assert list_daily_order_figures(today, today) == [
        DailyOrderFigures(day=today, order_count=0, revenue=Decimal("0.00"))
    ]


def test_top_products_group_by_the_products_current_identity_not_the_order_snapshot() -> None:
    """OrderItem freezes product_name/variant_name at the moment of sale (ADR 0009's
    reasoning applied to the order document); this report exists to decide what to
    restock, which is a question about the catalogue today. Renaming the product after
    the sale must change what this report shows, not what the order still prints."""
    today = timezone.localdate()
    product = ProductFactory.create(name="Original name")
    variant_a = ProductVariantFactory.create(product=product, price=Decimal("100.00"))
    variant_b = ProductVariantFactory.create(product=product, price=Decimal("150.00"))
    order = an_order(OrderStatus.PAID, today, Decimal("350.00"))
    OrderItemFactory.create(
        order=order, variant=variant_a, quantity=2, unit_price=Decimal("100.00")
    )
    OrderItemFactory.create(
        order=order, variant=variant_b, quantity=1, unit_price=Decimal("150.00")
    )
    product.name = "Renamed after the sale"
    product.save()

    top = list(list_top_products(today, today))

    assert len(top) == 1
    assert top[0].name == "Renamed after the sale"
    # quantity_sold and revenue are annotations list_top_products adds at query time,
    # invisible to django-stubs, which only knows Product's own declared fields.
    assert top[0].quantity_sold == 3  # type: ignore[attr-defined]
    assert top[0].revenue == Decimal("350.00")  # type: ignore[attr-defined]


def test_top_products_excludes_orders_outside_the_revenue_statuses() -> None:
    today = timezone.localdate()
    order = an_order(OrderStatus.CANCELLED, today, Decimal("500.00"))
    OrderItemFactory.create(
        order=order,
        quantity=5,
        unit_price=Decimal("100.00"),
        variant=ProductVariantFactory.create(),
    )

    assert list(list_top_products(today, today)) == []


def test_daily_figures_fill_the_gaps_between_days_that_had_no_orders() -> None:
    today = timezone.localdate()
    an_order(OrderStatus.PAID, today - timedelta(days=2), Decimal("100.00"))
    an_order(OrderStatus.PAID, today, Decimal("50.00"))

    figures = list_daily_order_figures(today - timedelta(days=2), today)

    assert figures == [
        DailyOrderFigures(day=today - timedelta(days=2), order_count=1, revenue=Decimal("100.00")),
        DailyOrderFigures(day=today - timedelta(days=1), order_count=0, revenue=Decimal("0.00")),
        DailyOrderFigures(day=today, order_count=1, revenue=Decimal("50.00")),
    ]


def test_the_page_hands_the_template_decimals_not_floats() -> None:
    an_order(OrderStatus.PAID, timezone.localdate(), Decimal("123.45"))

    response = an_administrator().get(ANALYTICS_URL)

    assert isinstance(response.context["summary"].revenue, Decimal)
    assert isinstance(response.context["summary"].average_order_value, Decimal)
    for row in response.context["daily_figures"]:
        assert isinstance(row.revenue, Decimal)


def test_the_page_answers_200_for_somebody_holding_the_sales_report_right() -> None:
    """an_administrator is a superuser, which is what holds core.view_sales_report.

    Being staff is not enough and has not been since roles were added: what refuses a
    staff member without that right is core.tests.test_admin_roles.
    """
    assert an_administrator().get(ANALYTICS_URL).status_code == 200


def test_an_ordinary_customer_is_refused() -> None:
    client = Client()
    client.force_login(UserFactory.create())

    assert client.get(ANALYTICS_URL).status_code != 200


def test_an_anonymous_visitor_is_refused() -> None:
    assert Client().get(ANALYTICS_URL).status_code != 200


def test_the_admin_index_links_to_the_analytics_page() -> None:
    response = an_administrator().get("/admin/", headers={"accept-language": "en"})

    assert reverse("admin:analytics") in response.content.decode()


def test_the_page_pins_its_english_text() -> None:
    response = an_administrator().get(ANALYTICS_URL, headers={"accept-language": "en"})

    content = response.content.decode()
    assert "Sales analytics" in content
    assert "Revenue" in content
    assert "Top products" in content
    assert "Orders and revenue by day" in content


def test_a_missing_period_defaults_to_the_last_30_days() -> None:
    response = an_administrator().get(ANALYTICS_URL)

    today = timezone.localdate()
    assert response.context["date_to"] == today
    assert response.context["date_from"] == today - timedelta(days=29)


def test_an_invalid_period_falls_back_to_the_default_instead_of_raising() -> None:
    response = an_administrator().get(
        ANALYTICS_URL, {"placed_after": "not-a-date", "placed_before": "also-not-a-date"}
    )

    today = timezone.localdate()
    assert response.status_code == 200
    assert response.context["date_from"] == today - timedelta(days=29)
    assert response.context["date_to"] == today


def test_the_period_is_read_from_the_query_string_so_a_link_can_be_shared() -> None:
    response = an_administrator().get(
        ANALYTICS_URL, {"placed_after": "2020-01-01", "placed_before": "2020-01-31"}
    )

    assert response.context["date_from"] == date(2020, 1, 1)
    assert response.context["date_to"] == date(2020, 1, 31)


def test_the_page_query_count_does_not_grow_with_more_orders_and_products() -> None:
    client = an_administrator()
    today = timezone.localdate()
    for _ in range(3):
        order = an_order(OrderStatus.PAID, today, Decimal("100.00"))
        OrderItemFactory.create(order=order, variant=ProductVariantFactory.create())

    with CaptureQueriesContext(connection) as few_rows:
        assert client.get(ANALYTICS_URL).status_code == 200

    for _ in range(20):
        order = an_order(OrderStatus.PAID, today, Decimal("100.00"))
        OrderItemFactory.create(order=order, variant=ProductVariantFactory.create())

    with CaptureQueriesContext(connection) as more_rows:
        assert client.get(ANALYTICS_URL).status_code == 200

    assert len(more_rows) <= len(few_rows)


def test_the_page_query_count_does_not_grow_with_a_wider_period() -> None:
    client = an_administrator()
    today = timezone.localdate()
    for days_ago in range(5):
        order = an_order(OrderStatus.PAID, today - timedelta(days=days_ago), Decimal("100.00"))
        OrderItemFactory.create(order=order, variant=ProductVariantFactory.create())

    with CaptureQueriesContext(connection) as narrow_period:
        assert (
            client.get(
                ANALYTICS_URL, {"placed_after": (today - timedelta(days=5)).isoformat()}
            ).status_code
            == 200
        )

    with CaptureQueriesContext(connection) as wide_period:
        assert (
            client.get(
                ANALYTICS_URL, {"placed_after": (today - timedelta(days=365)).isoformat()}
            ).status_code
            == 200
        )

    assert len(wide_period) <= len(narrow_period)
