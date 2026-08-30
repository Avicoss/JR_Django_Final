"""Order history: filtered, paginated, and never anyone else's.

get_queryset is built from orders.selectors.list_customer_orders, which takes only the
signed-in customer -- the same shape get_customer_order already gives order_detail and
cancel_order. Nothing arriving in the query string or the path can turn this into
somebody else's history; that is the one thing every test below is really about.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone
from pytest_django.fixtures import DjangoAssertNumQueries

from orders.models import Order, OrderStatus
from orders.tests.factories import OrderFactory, OrderItemFactory
from orders.views import ORDERS_PER_PAGE
from users.models import User
from users.tests.factories import DEFAULT_PASSWORD, UserFactory

pytestmark = pytest.mark.django_db

HISTORY_URL = "/en/account/orders/"
LOGIN_URL = "/en/account/login/"


def an_order(
    customer: User,
    status: str = OrderStatus.PENDING,
    placed_days_ago: int = 0,
    quantities: tuple[int, ...] = (1,),
) -> Order:
    order = OrderFactory.create(customer=customer, status=status)
    for quantity in quantities:
        OrderItemFactory.create(order=order, quantity=quantity)
    if placed_days_ago:
        Order.objects.filter(pk=order.pk).update(
            created_at=timezone.now() - timedelta(days=placed_days_ago)
        )
    return order


def signed_in(customer: User) -> Client:
    client = Client()
    client.force_login(customer)
    return client


def _listed_numbers(response: Any) -> list[str]:
    return [order.number for order in response.context["orders"]]


def test_the_history_lists_only_the_signed_in_customers_orders(client: Client) -> None:
    owner = UserFactory.create()
    stranger = UserFactory.create()
    mine = an_order(owner)
    an_order(stranger)

    response = signed_in(owner).get(HISTORY_URL)

    assert _listed_numbers(response) == [mine.number]


def test_somebody_elses_order_does_not_open_by_direct_link(client: Client) -> None:
    owner = UserFactory.create()
    stranger = UserFactory.create()
    order = an_order(owner)

    response = signed_in(stranger).get(f"/en/orders/{order.number}/")

    # 404 and not 403: a refusal that named the order would confirm the number is real,
    # the same reasoning cancel_order's own test already holds it to.
    assert response.status_code == 404


def test_an_anonymous_visitor_is_sent_to_login_and_back_to_the_history(client: Client) -> None:
    customer = UserFactory.create()

    redirected = client.get(HISTORY_URL)
    assert redirected.status_code == 302
    assert redirected.headers["Location"] == f"{LOGIN_URL}?next={HISTORY_URL}"

    logged_in = client.post(
        redirected.headers["Location"],
        {"email": customer.email, "password": DEFAULT_PASSWORD},
    )

    assert logged_in.status_code == 302
    assert logged_in.headers["Location"] == HISTORY_URL


def test_the_status_filter_narrows_the_history(client: Client) -> None:
    owner = UserFactory.create()
    paid = an_order(owner, status=OrderStatus.PAID)
    an_order(owner, status=OrderStatus.PENDING)

    response = signed_in(owner).get(HISTORY_URL, {"status": OrderStatus.PAID})

    assert _listed_numbers(response) == [paid.number]


def test_the_period_filter_narrows_the_history(client: Client) -> None:
    owner = UserFactory.create()
    recent = an_order(owner, placed_days_ago=1)
    an_order(owner, placed_days_ago=30)
    cutoff = (timezone.now() - timedelta(days=5)).date().isoformat()

    response = signed_in(owner).get(HISTORY_URL, {"placed_after": cutoff})

    assert _listed_numbers(response) == [recent.number]


def test_the_status_and_period_filters_combine(client: Client) -> None:
    owner = UserFactory.create()
    wanted = an_order(owner, status=OrderStatus.PAID, placed_days_ago=1)
    an_order(owner, status=OrderStatus.PENDING, placed_days_ago=1)
    an_order(owner, status=OrderStatus.PAID, placed_days_ago=30)
    cutoff = (timezone.now() - timedelta(days=5)).date().isoformat()

    response = signed_in(owner).get(
        HISTORY_URL, {"status": OrderStatus.PAID, "placed_after": cutoff}
    )

    assert _listed_numbers(response) == [wanted.number]


def _walk_every_page(client: Client) -> list[str]:
    """Collect every page's orders in turn, rewriting a row between requests.

    The rewrite is the point, the same as catalog's own pagination walk: an UPDATE
    moves the row to the end of the heap, so a listing whose ordering leaves rows tied
    would come back in a different sequence on the next page than it did on the first,
    which is exactly how a customer ends up seeing one order twice and another never.
    Order.Meta.ordering already ends in -id, so this is a regression guard rather than
    a search for a live bug.
    """
    collected: list[str] = []
    page = 1
    while True:
        response = client.get(HISTORY_URL, {"page": str(page)})
        assert response.status_code == 200
        collected += _listed_numbers(response)
        Order.objects.filter(number=collected[-1]).update(discount_amount="0.00")
        if not response.context["page_obj"].has_next():
            return collected
        page += 1


def test_pagination_is_complete_without_repeats_or_gaps(client: Client) -> None:
    owner = UserFactory.create()
    for _ in range(ORDERS_PER_PAGE * 2 + 3):
        an_order(owner)
    Order.objects.filter(customer=owner).update(created_at="2026-01-01T09:00:00+02:00")
    expected = set(Order.objects.filter(customer=owner).values_list("number", flat=True))

    collected = _walk_every_page(signed_in(owner))

    assert len(collected) == len(expected)
    assert set(collected) == expected


def test_the_history_keeps_its_query_count_flat_as_orders_and_items_grow(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    owner = UserFactory.create()
    for _ in range(3):
        an_order(owner, quantities=(1, 2))
    session = signed_in(owner)
    with django_assert_num_queries(6):
        session.get(HISTORY_URL)

    for _ in range(20):
        an_order(owner, quantities=(1, 2, 3))
    with django_assert_num_queries(6):
        session.get(HISTORY_URL)


def test_an_empty_history_answers_200_with_something_to_do(client: Client) -> None:
    owner = UserFactory.create()

    response = signed_in(owner).get(HISTORY_URL)

    assert response.status_code == 200
    assert "No orders yet" in response.content.decode()


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_the_history_answers_under_every_language_prefix(client: Client, language: str) -> None:
    owner = UserFactory.create()
    an_order(owner)

    response = signed_in(owner).get(f"/{language}/account/orders/")

    assert response.status_code == 200
    assert response.headers["Content-Language"] == language


def test_an_htmx_request_answers_with_the_list_alone(client: Client) -> None:
    owner = UserFactory.create()
    an_order(owner)

    body = signed_in(owner).get(HISTORY_URL, headers={"hx-request": "true"}).content.decode()

    assert 'id="order-results"' in body
    assert "site-header" not in body
    assert "<html" not in body


def test_a_history_restore_answers_with_the_whole_page(client: Client) -> None:
    owner = UserFactory.create()
    an_order(owner)

    body = (
        signed_in(owner)
        .get(
            HISTORY_URL,
            headers={"hx-request": "true", "hx-history-restore-request": "true"},
        )
        .content.decode()
    )

    assert "site-header" in body
    assert 'id="order-results"' in body


def test_the_form_and_the_pagination_work_without_javascript(client: Client) -> None:
    owner = UserFactory.create()
    for _ in range(ORDERS_PER_PAGE + 1):
        an_order(owner)

    body = signed_in(owner).get(HISTORY_URL).content.decode()

    assert 'method="get"' in body
    assert f'action="{HISTORY_URL}"' in body
    assert 'href="?page=2"' in body
