"""Generate a synthetic catalogue and order history at a size the query planner has
real choices over -- task 7.2 asks for on the order of 20 000 products with their
variants and 200 000 orders spread across about three years, so that the plans
measured for that task are the plans production will actually run, not a demo
catalogue's.

This is a measurement tool, not a fixture. `seed_catalog` stays what a reviewer runs
to look at the shop -- its 200 products are meant to be looked at, this command's rows
are meant to be counted. The two are kept apart on purpose: every row this command
writes is namespaced (`bench-` product slugs, an `@benchmark.invalid` customer
domain) so it can be told apart from seed_catalog's rows and removed with --purge
without touching a single one of them. Categories and brands are the one thing shared
between the two commands -- catalog.management.commands.seed_catalog.ensure_categories
and ensure_brands -- because a second tree or a second brand list would only be a
second thing to keep in step with the first, and neither is what this command exists
to vary.

Why the shape below is not the failure this task warns about: a run of 19 999
near-identical product names once produced a sequential scan and nearly passed for a
defect. What made that run degenerate was not its size, it was that every name differed
only in a trailing counter -- "Product 00001", "Product 00002" -- which gives a
trigram index almost nothing to distinguish rows by. Every product name here is built
from three things that vary independently and are drawn from real vocabulary: a
(brand, series) pair from seed_catalog's own 170-odd real lines, a finish drawn from a
few dozen colours and finishes an actual tackle catalogue uses, and a trim drawn from a
dozen real model-year and edition words. Two products can still share a finish or a
trim -- "Silver" and "Elite" are not supposed to be unique, any more than they are in a
real catalogue -- but the combination of brand, series, finish and trim is what a
customer's search term matches against, and that combination repeats only by the same
coincidence a real catalogue's would.
"""

import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import override

from cart.models import Cart, CartItem
from catalog.management.commands.seed_catalog import (
    LEAVES,
    LeafSpec,
    ensure_brands,
    ensure_categories,
)
from catalog.models import Brand, Category, Product, ProductVariant
from inventory.models import MovementKind, StockItem, StockMovement
from orders.models import Order, OrderItem, OrderStatus
from users.models import User, canonical_email

DEFAULT_PRODUCT_COUNT = 20_000
DEFAULT_ORDER_COUNT = 200_000
DEFAULT_CUSTOMER_COUNT = 15_000

# Both prefixes are the whole of --purge's targeting: every row this command writes
# carries one of them, and nothing seed_catalog writes ever does.
SLUG_PREFIX = "bench-"
CUSTOMER_EMAIL_DOMAIN = "benchmark.invalid"

# Real finishes and colourways a tackle catalogue actually uses, not a counter. Reused
# across every leaf category on purpose -- "Silver" recurring across brands is what a
# real catalogue looks like, and it is the (brand, series, finish, trim) combination
# that has to stay varied, not any one word in it.
FINISHES = (
    "Silver",
    "Gold",
    "Copper",
    "Bronze",
    "Matte Black",
    "Gunmetal",
    "Chrome",
    "Firetiger",
    "Chartreuse",
    "Perch",
    "Roach",
    "Ghost",
    "UV Pink",
    "UV Orange",
    "Olive Green",
    "Natural Shad",
    "Tiger Stripe",
    "Smoke",
    "Ice Blue",
    "Sunset Red",
    "Clear",
    "Frost White",
    "Root Beer",
    "Motor Oil",
    "Watermelon",
    "Pumpkin Seed",
    "Blue Back Herring",
    "Ayu",
    "Ghost Minnow",
    "Rainbow Trout",
    "Brown Trout",
    "Char",
    "Amber",
    "Emerald",
    "Charcoal",
    "Sand",
    "Khaki",
    "Slate",
    "Onyx",
    "Titanium",
    "Graphite Grey",
    "Deep Purple",
    "Hot Pink",
    "Lime",
    "Mustard",
    "Cinnamon",
    "Walnut",
    "Moss",
    "Storm Grey",
    "Midnight Blue",
    "Coral",
)

# Real model-year and edition words, likewise reused across brands on purpose.
TRIMS = (
    "Mk1",
    "Mk2",
    "Mk3",
    "SE",
    "LTD",
    "Pro",
    "Elite",
    "Tournament",
    "Custom",
    "2023",
    "2024",
    "2025",
)

CITIES = (
    ("Kyivska", "Kyiv", "01001"),
    ("Lvivska", "Lviv", "79000"),
    ("Kharkivska", "Kharkiv", "61000"),
    ("Odeska", "Odesa", "65000"),
    ("Dniprovska", "Dnipro", "49000"),
    ("Zaporizka", "Zaporizhzhia", "69000"),
    ("Vinnytska", "Vinnytsia", "21000"),
    ("Poltavska", "Poltava", "36000"),
    ("Chernihivska", "Chernihiv", "14000"),
    ("Sumska", "Sumy", "40000"),
    ("Rivnenska", "Rivne", "33000"),
    ("Khmelnytska", "Khmelnytskyi", "29000"),
)

SHIPPING_METHODS = ("Carrier branch pickup point", "Courier to the door", "Post office pickup")

# The status mix an order this old is likely to carry, and the weight each gets. The
# split matches the one order_analytics_period_idx's own comment measured against --
# about 80 per cent of orders count as a sale -- so a plan measured against this seed
# is a plan measured against the same shape the index was sized for.
STATUS_WEIGHTS: tuple[tuple[str, int], ...] = (
    (OrderStatus.PENDING, 1),
    (OrderStatus.PAID, 15),
    (OrderStatus.SHIPPED, 20),
    (OrderStatus.DELIVERED, 45),
    (OrderStatus.CANCELLED, 19),
)

PRODUCT_CHUNK = 2_000
ORDER_CHUNK = 5_000

# How many of the customer pool are seeded to look like a regular: most customers place
# one or two orders over three years, a handful place many more. A flat distribution
# would leave list_customer_orders's own index -- built for one customer's history to
# stay small against the whole table -- with nothing to actually be measured against.
POWER_CUSTOMER_FRACTION = 0.01
POWER_CUSTOMER_WEIGHT = 15


@dataclass(frozen=True)
class _CatalogueLine:
    leaf_slug: str
    brand_name: str
    series: str


@dataclass(frozen=True)
class _ProductPlan:
    """What a product's variants are built from, kept alongside the row rather than
    on it: none of this is a column, and a Product instance carrying extra attributes
    mypy cannot see is a second, untyped shape for every later reader to work around."""

    product: Product
    leaf: LeafSpec
    base_price: Decimal
    rng_seed: str
    # The product's position over the whole run, not just within its chunk -- used to
    # build a variant SKU that stays unique across chunks. enumerate() over one
    # chunk's plans would restart at zero every PRODUCT_CHUNK products and collide.
    global_index: int


def _translated(field_name: str, value: str) -> dict[str, str]:
    """The same value copied into every language column this project keeps.

    Brand, model and finish names are spelled the same in every language this shop
    sells in (seed_catalog makes the identical choice for a brand and a series), so
    there is nothing to translate -- only three columns to fill so that no language
    reads as though the product were never entered.
    """
    return {f"{field_name}_{language}": value for language in ("uk", "ru", "en")}


def _catalogue_lines() -> list[_CatalogueLine]:
    return [
        _CatalogueLine(leaf_slug, brand, series)
        for leaf_slug, leaf in LEAVES.items()
        for brand, series in leaf.lines
    ]


def _weighted_choice(rng: random.Random, weights: tuple[tuple[str, int], ...]) -> str:
    population = [value for value, _ in weights]
    only_weights = [weight for _, weight in weights]
    return rng.choices(population, weights=only_weights, k=1)[0]


def _random_moment(rng: random.Random, start: datetime, end: datetime) -> datetime:
    return start + timedelta(seconds=rng.uniform(0, (end - start).total_seconds()))


class Command(BaseCommand):
    help = (
        "Seed a synthetic catalogue and order history at benchmark scale, namespaced "
        "so it can be told apart from seed_catalog's demo data and removed on its own."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--products", type=int, default=DEFAULT_PRODUCT_COUNT)
        parser.add_argument("--orders", type=int, default=DEFAULT_ORDER_COUNT)
        parser.add_argument("--customers", type=int, default=DEFAULT_CUSTOMER_COUNT)
        parser.add_argument(
            "--purge",
            action="store_true",
            help="Delete everything a previous run of this command seeded, then stop.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        with override("uk"):
            if options["purge"]:
                self._purge()
                return
            self._seed(options["products"], options["orders"], options["customers"])

    # -- catalogue -----------------------------------------------------------------

    def _seed(self, product_count: int, order_count: int, customer_count: int) -> None:
        already = Product.objects.filter(slug__startswith=SLUG_PREFIX).count()
        if already >= product_count:
            self.stdout.write(
                f"{already} benchmark products already exist (>= {product_count} asked "
                "for) -- run --purge first to reseed."
            )
        else:
            categories = ensure_categories()
            brands = ensure_brands()
            self._seed_catalogue(product_count, categories, brands)

        if Order.objects.filter(customer__email__endswith=f"@{CUSTOMER_EMAIL_DOMAIN}").exists():
            self.stdout.write("benchmark orders already exist -- run --purge first to reseed.")
            return
        customers = self._seed_customers(customer_count)
        self._seed_orders(order_count, customers)
        self._seed_carts(customers)

    def _seed_catalogue(
        self, product_count: int, categories: dict[str, Category], brands: dict[str, Brand]
    ) -> None:
        lines = _catalogue_lines()
        rng = random.Random(f"{SLUG_PREFIX}catalogue")
        window_end = timezone.now()
        window_start = window_end - timedelta(days=3 * 365)

        seeded = 0
        index = 0
        while seeded < product_count:
            chunk_target = min(PRODUCT_CHUNK, product_count - seeded)
            plans: list[_ProductPlan] = []
            created_ats: list[datetime] = []
            for _ in range(chunk_target):
                line = lines[index % len(lines)]
                leaf = LEAVES[line.leaf_slug]
                finish = FINISHES[rng.randrange(len(FINISHES))]
                trim = TRIMS[rng.randrange(len(TRIMS))]
                display_name = f"{line.brand_name} {line.series} {finish} {trim}"
                line_slug = slugify(f"{line.brand_name}-{line.series}")[:60]
                slug = f"{SLUG_PREFIX}{index:06d}-{line_slug}"
                description = leaf.description["uk"].format(
                    brand=line.brand_name, series=line.series
                )
                low, high = leaf.price_band
                base_price = Decimal(rng.randrange(low, high, 10))

                product = Product(
                    slug=slug,
                    name=display_name,
                    description=description,
                    category=categories[line.leaf_slug],
                    brand=brands[line.brand_name],
                    **_translated("name", display_name),
                    **_translated("description", description),
                )
                plans.append(_ProductPlan(product, leaf, base_price, slug, index))
                created_ats.append(_random_moment(rng, window_start, window_end))
                index += 1

            with transaction.atomic():
                products = [plan.product for plan in plans]
                Product.objects.bulk_create(products, batch_size=PRODUCT_CHUNK)
                # bulk_create's INSERT applies auto_now_add at the database, ignoring
                # whatever was set in Python -- the same reason _seed_orders below
                # fixes up Order.created_at with a second, explicit pass.
                for product, created_at in zip(products, created_ats, strict=True):
                    product.created_at = created_at
                Product.objects.bulk_update(products, ["created_at"], batch_size=PRODUCT_CHUNK)
                self._seed_variants_and_stock(plans)

            seeded += chunk_target
            self.stdout.write(f"products {seeded}/{product_count}")

    def _seed_variants_and_stock(self, plans: list[_ProductPlan]) -> None:
        variants: list[ProductVariant] = []
        for plan in plans:
            rng = random.Random(plan.rng_seed)
            available = plan.leaf.variants
            start = rng.randrange(0, max(1, len(available) - 1))
            length = rng.randint(1, min(4, len(available) - start))
            for position, spec in enumerate(available[start : start + length]):
                varies = plan.leaf.price_varies_by_variant
                step = position * (plan.base_price // 12) if varies else 0
                price = Decimal(plan.base_price + step).quantize(Decimal("0.01"))
                variants.append(
                    ProductVariant(
                        product=plan.product,
                        sku=f"BENCH-{plan.global_index:07d}-{position}",
                        name=spec.names["uk"],
                        price=price,
                        attributes=spec.attributes,
                        position=position,
                        **_translated("name", spec.names["uk"]),
                    )
                )
        ProductVariant.objects.bulk_create(variants, batch_size=PRODUCT_CHUNK * 4)
        self._seed_stock(variants)

    def _seed_stock(self, variants: list[ProductVariant]) -> None:
        """Give each variant its opening stock directly, in bulk.

        inventory.services.record_movement is the only path that may move a live
        counter -- it exists to take the row lock a concurrent reservation and a
        concurrent receipt would otherwise race on. Nothing else touches this database
        while it seeds, so there is no race to lock against; what the ledger rule in
        docs/CONVENTIONS.md section 8 actually asks for -- that a stock number be
        explained by its movements -- is kept just as completely here: every StockItem
        row below carries exactly one matching RECEIPT movement for the same quantity,
        or no row at all for a variant left out of stock, precisely as record_movement
        would have left it. What is skipped is only the per-row transaction and lock,
        which would turn this into the hour-long loop the task's timing budget does not
        allow for sixty-odd thousand rows with nothing concurrent to protect against.
        """
        rng = random.Random(f"{SLUG_PREFIX}stock")
        stock_items = [
            StockItem(variant=variant, quantity_on_hand=rng.randint(3, 80), quantity_reserved=0)
            for variant in variants
            if rng.random() >= 0.12
        ]
        StockItem.objects.bulk_create(stock_items, batch_size=PRODUCT_CHUNK * 4)
        movements = [
            StockMovement(
                stock_item=stock_item,
                kind=MovementKind.RECEIPT,
                quantity=stock_item.quantity_on_hand,
                note="Opening stock (benchmark)",
            )
            for stock_item in stock_items
        ]
        StockMovement.objects.bulk_create(movements, batch_size=PRODUCT_CHUNK * 4)

    # -- customers and orders --------------------------------------------------------

    def _seed_customers(self, customer_count: int) -> list[User]:
        unusable_password = make_password(None)
        customers = [
            User(
                email=canonical_email(f"bench-customer-{i:06d}@{CUSTOMER_EMAIL_DOMAIN}"),
                first_name="Benchmark",
                last_name=f"Customer {i}",
                password=unusable_password,
            )
            for i in range(customer_count)
        ]
        User.objects.bulk_create(customers, batch_size=PRODUCT_CHUNK)
        self.stdout.write(f"customers {customer_count}")
        return customers

    def _seed_orders(self, order_count: int, customers: list[User]) -> None:
        # sku, name, product name, price -- everything an OrderItem snapshots, read
        # once for the whole run rather than per chunk: the pool is a few tens of
        # thousands of rows, comfortably held in memory, and re-querying it forty times
        # for the same answer would only be forty round trips this command does not
        # need to make.
        variant_rows = ProductVariant.objects.filter(sku__startswith="BENCH-").select_related(
            "product"
        )
        variant_pool = [
            (variant.pk, variant.sku, variant.name, variant.product.name, variant.price)
            for variant in variant_rows.iterator()
        ]
        if not variant_pool:
            self.stdout.write("no benchmark variants to build orders from -- seed products first")
            return

        rng = random.Random(f"{SLUG_PREFIX}orders")
        window_end = timezone.now()
        window_start = window_end - timedelta(days=3 * 365)
        recent_start = window_end - timedelta(days=3)

        power_cutoff = max(1, int(len(customers) * POWER_CUSTOMER_FRACTION))
        customer_weights = [POWER_CUSTOMER_WEIGHT] * power_cutoff + [1] * (
            len(customers) - power_cutoff
        )

        seeded = 0
        while seeded < order_count:
            chunk_target = min(ORDER_CHUNK, order_count - seeded)
            orders: list[Order] = []
            created_ats: list[datetime] = []
            order_lines: list[list[tuple[int, str, str, str, Decimal, int]]] = []
            for _ in range(chunk_target):
                status = _weighted_choice(rng, STATUS_WEIGHTS)
                # Pending orders are a vanishing, recent slice in the real table --
                # order_pending_created_idx's own comment measured against exactly
                # this shape -- because an order sits in that state for only a short
                # timeout before it is paid or expires, never for three years.
                placed_at = (
                    _random_moment(rng, recent_start, window_end)
                    if status == OrderStatus.PENDING
                    else _random_moment(rng, window_start, window_end)
                )

                item_count = rng.randint(1, 4)
                lines = [(*rng.choice(variant_pool), rng.randint(1, 3)) for _ in range(item_count)]
                items_subtotal = sum(
                    (price * quantity for _, _, _, _, price, quantity in lines), Decimal("0.00")
                )
                region, city, postal_code = CITIES[rng.randrange(len(CITIES))]
                shipping_cost = Decimal(rng.choice((0, 60, 90, 120)))
                total_price = items_subtotal + shipping_cost

                order = Order(
                    customer=rng.choices(customers, weights=customer_weights, k=1)[0],
                    status=status,
                    items_subtotal=items_subtotal,
                    shipping_cost=shipping_cost,
                    shipping_method_name=rng.choice(SHIPPING_METHODS),
                    discount_amount=Decimal("0.00"),
                    total_price=total_price,
                    contact_email=f"bench-order-{seeded + len(orders):07d}@{CUSTOMER_EMAIL_DOMAIN}",
                    contact_phone="+380501234567",
                    recipient_name="Benchmark Customer",
                    recipient_phone="+380501234567",
                    region=region,
                    city=city,
                    street="Test street",
                    building=str(rng.randint(1, 200)),
                    apartment="",
                    postal_code=postal_code,
                )
                orders.append(order)
                created_ats.append(placed_at)
                order_lines.append(lines)

            with transaction.atomic():
                Order.objects.bulk_create(orders, batch_size=ORDER_CHUNK)
                for order, created_at in zip(orders, created_ats, strict=True):
                    order.created_at = created_at
                Order.objects.bulk_update(orders, ["created_at"], batch_size=ORDER_CHUNK)
                self._seed_order_items(orders, order_lines)

            seeded += chunk_target
            self.stdout.write(f"orders {seeded}/{order_count}")

    def _seed_order_items(
        self,
        orders: list[Order],
        order_lines: list[list[tuple[int, str, str, str, Decimal, int]]],
    ) -> None:
        items = [
            OrderItem(
                order=order,
                variant_id=variant_id,
                quantity=quantity,
                unit_price=price,
                product_name=product_name,
                variant_name=variant_name,
                variant_sku=sku,
            )
            for order, lines in zip(orders, order_lines, strict=True)
            for variant_id, sku, variant_name, product_name, price, quantity in lines
        ]
        OrderItem.objects.bulk_create(items, batch_size=ORDER_CHUNK * 4)

    # -- carts -------------------------------------------------------------------------

    def _seed_carts(self, customers: list[User]) -> None:
        """One cart per benchmark customer (ADR 0002's one-cart-per-account), spread
        across a range of ages and states so cart.selectors.list_abandoned_cart_
        candidates (task 9.3) has a realistic table to be measured against instead of
        an empty one: some carts hold nothing at all, some have already had their one
        message, and every one of them has an owner who might have opted out.
        """
        variant_ids = list(
            ProductVariant.objects.filter(sku__startswith="BENCH-").values_list("pk", flat=True)
        )
        if not variant_ids:
            self.stdout.write("no benchmark variants to build carts from -- seed products first")
            return

        rng = random.Random(f"{SLUG_PREFIX}carts")
        window_end = timezone.now()
        window_start = window_end - timedelta(days=14)

        seeded = 0
        while seeded < len(customers):
            chunk = customers[seeded : seeded + PRODUCT_CHUNK]
            with transaction.atomic():
                carts = Cart.objects.bulk_create(
                    [Cart(customer=customer) for customer in chunk], batch_size=PRODUCT_CHUNK
                )
                self._seed_cart_lines_and_state(carts, variant_ids, rng, window_start, window_end)
            seeded += len(chunk)
            self.stdout.write(f"carts {seeded}/{len(customers)}")

    def _seed_cart_lines_and_state(
        self,
        carts: list[Cart],
        variant_ids: list[int],
        rng: random.Random,
        window_start: datetime,
        window_end: datetime,
    ) -> None:
        items: list[CartItem] = []
        updated_ats: list[datetime] = []
        sent_ats: list[datetime | None] = []
        for cart in carts:
            # A slice is never shopped from at all -- the empty-cart case
            # list_abandoned_cart_candidates has to exclude regardless of age.
            has_lines = rng.random() >= 0.1
            if has_lines:
                variant_count = min(rng.randint(1, 4), len(variant_ids))
                for variant_id in rng.sample(variant_ids, k=variant_count):
                    items.append(
                        CartItem(cart=cart, variant_id=variant_id, quantity=rng.randint(1, 3))
                    )
            touched_at = _random_moment(rng, window_start, window_end)
            updated_ats.append(touched_at)
            # "One message per cart, ever" (task 9.3) means an account that has ever
            # abandoned a full cart is, in a shop old enough to have 200 000 customers,
            # overwhelmingly likely to have already received it. 95 per cent of carts
            # that hold anything are seeded as already sent, so that true candidates --
            # holding lines and never yet written to -- land around 2-3 per cent of the
            # whole table, the vanishing-fraction shape this query was measured against.
            already_sent = has_lines and rng.random() < 0.95
            sent_ats.append(touched_at if already_sent else None)
        CartItem.objects.bulk_create(items, batch_size=PRODUCT_CHUNK * 4)
        for cart, updated_at, sent_at in zip(carts, updated_ats, sent_ats, strict=True):
            cart.updated_at = updated_at
            cart.abandoned_email_sent_at = sent_at
        Cart.objects.bulk_update(
            carts, ["updated_at", "abandoned_email_sent_at"], batch_size=PRODUCT_CHUNK
        )
        # A small, realistic slice of the owners has already followed an opt-out link
        # on some earlier message -- realistic enough that the join to users_user has
        # something to filter on rather than passing every row it sees.
        opted_out = [
            cart.customer for cart in carts if cart.customer is not None and rng.random() < 0.02
        ]
        if opted_out:
            for customer in opted_out:
                customer.abandoned_cart_opt_out_at = timezone.now()
            User.objects.bulk_update(opted_out, ["abandoned_cart_opt_out_at"])

    # -- purge -----------------------------------------------------------------------

    def _purge(self) -> None:
        orders = Order.objects.filter(customer__email__endswith=f"@{CUSTOMER_EMAIL_DOMAIN}")
        deleted_orders = orders.count()
        orders.delete()

        # Carts and their lines are not queried separately: Cart.customer is CASCADE
        # (cart.models), so deleting the benchmark customers below takes their carts
        # with them. _breakdown is read only to report how many, not to drive anything.
        _deleted_customers, _breakdown = User.objects.filter(
            email__endswith=f"@{CUSTOMER_EMAIL_DOMAIN}"
        ).delete()
        deleted_customers: int = _breakdown.get("users.User", 0)
        deleted_carts: int = _breakdown.get("cart.Cart", 0)

        products = Product.objects.filter(slug__startswith=SLUG_PREFIX)
        deleted_products = products.count()
        products.delete()

        self.stdout.write(
            f"deleted: orders {deleted_orders}, customers {deleted_customers}, "
            f"carts {deleted_carts}, products {deleted_products}"
        )
