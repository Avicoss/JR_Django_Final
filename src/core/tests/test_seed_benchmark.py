"""core.management.commands.seed_benchmark -- the same shape of guard
catalog.tests.test_seed_catalog.py already keeps over seed_catalog, applied to the
benchmark seeder: namespaced rows, an idempotent second run, a clean purge, and the
one invariant a bulk-inserted stock ledger has to keep exactly as record_movement
would have left it.

Counts are kept small on purpose -- what is under test is the command's shape, not its
throughput at 20 000 products, which task 7.2's own report is where that was measured.
"""

from datetime import timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from catalog.models import Category, Product, ProductVariant
from inventory.models import StockItem
from inventory.tests.test_ledger import replay_from_zero
from orders.models import Order, OrderItem, OrderStatus
from users.models import User

PRODUCTS = 30
ORDERS = 80
CUSTOMERS = 20


def seed(**options: object) -> None:
    call_command(
        "seed_benchmark",
        stdout=StringIO(),
        products=PRODUCTS,
        orders=ORDERS,
        customers=CUSTOMERS,
        **options,
    )


def purge() -> None:
    call_command("seed_benchmark", stdout=StringIO(), purge=True)


@pytest.fixture
def seeded_benchmark() -> None:
    seed()


@pytest.mark.django_db
def test_seeding_creates_the_asked_for_products_customers_and_orders(
    seeded_benchmark: None,
) -> None:
    assert Product.objects.filter(slug__startswith="bench-").count() == PRODUCTS
    assert ProductVariant.objects.filter(sku__startswith="BENCH-").exists()
    assert User.objects.filter(email__endswith="@benchmark.invalid").count() == CUSTOMERS
    orders = Order.objects.filter(customer__email__endswith="@benchmark.invalid")
    assert orders.count() == ORDERS
    assert OrderItem.objects.filter(order__in=orders).exists()


@pytest.mark.django_db
def test_a_second_run_without_purge_adds_nothing(seeded_benchmark: None) -> None:
    before = {model: model.objects.count() for model in (Product, ProductVariant, Order, OrderItem)}

    seed()

    assert {model: model.objects.count() for model in before} == before


@pytest.mark.django_db
def test_purge_removes_only_what_this_command_seeded(seeded_benchmark: None) -> None:
    # The category a benchmark product sits under is one of seed_catalog's real, shared
    # categories (ensure_categories), never a row this command owns -- purge must leave
    # it standing exactly as seed_catalog's own purge leaves a category still in use.
    benchmark_product = Product.objects.filter(slug__startswith="bench-").first()
    assert benchmark_product is not None
    shared_category_pk = benchmark_product.category_id

    purge()

    assert Product.objects.filter(slug__startswith="bench-").count() == 0
    assert ProductVariant.objects.filter(sku__startswith="BENCH-").exists() is False
    assert User.objects.filter(email__endswith="@benchmark.invalid").count() == 0
    assert Order.objects.filter(customer__email__endswith="@benchmark.invalid").count() == 0
    assert Category.objects.filter(pk=shared_category_pk).exists()


@pytest.mark.django_db
def test_every_stock_level_equals_a_replay_of_its_movements(seeded_benchmark: None) -> None:
    """The invariant docs/CONVENTIONS.md section 8 asks for: a stock number that is not
    explained by its movements is a defect, whether it was written by record_movement's
    row lock or, as here, by a bulk insert with nothing concurrent to lock against."""
    stock_items = StockItem.objects.filter(variant__sku__startswith="BENCH-").prefetch_related(
        "movements"
    )
    assert stock_items.exists()
    for stock_item in stock_items:
        assert stock_item.movements.exists()
        assert (
            stock_item.quantity_on_hand,
            stock_item.quantity_reserved,
        ) == replay_from_zero(stock_item)


@pytest.mark.django_db
def test_every_order_total_matches_its_own_lines(seeded_benchmark: None) -> None:
    orders = Order.objects.filter(customer__email__endswith="@benchmark.invalid")
    for order in orders:
        line_total = sum(
            (item.unit_price * item.quantity for item in order.items.all()), Decimal("0.00")
        )
        assert order.items_subtotal == line_total
        assert order.total_price == order.items_subtotal + order.shipping_cost


@pytest.mark.django_db
def test_pending_orders_are_a_recent_slice_and_the_rest_spread_further_back(
    seeded_benchmark: None,
) -> None:
    """order_pending_created_idx (orders.models.Order.Meta) is partial and sized for a
    pending order being a vanishing, recent fraction of the table -- the seed has to
    reproduce that shape, not just the status label, or a plan measured against it
    would be measured against a table the index was never built for."""
    orders = Order.objects.filter(customer__email__endswith="@benchmark.invalid")
    recent_cutoff = timezone.now() - timedelta(days=4)

    for order in orders.filter(status=OrderStatus.PENDING):
        assert order.created_at >= recent_cutoff

    older_orders = orders.exclude(status=OrderStatus.PENDING).filter(created_at__lt=recent_cutoff)
    assert older_orders.exists()


@pytest.mark.django_db
def test_product_names_vary_rather_than_repeating_a_counter(seeded_benchmark: None) -> None:
    """The failure task 7.2 warns against by name: a run of near-identical names once
    produced a sequential scan. Distinct names comfortably above the product count is
    the cheap signal that this run is not that shape."""
    names = set(Product.objects.filter(slug__startswith="bench-").values_list("name", flat=True))
    assert len(names) > PRODUCTS * 0.9
