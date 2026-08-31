from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from factory.declarations import LazyAttribute, LazyFunction, Sequence, SubFactory
from factory.django import DjangoModelFactory

from orders.tests.factories import OrderFactory
from promotions.models import DiscountCode, DiscountRedemption


class DiscountCodeFactory(DjangoModelFactory[DiscountCode]):
    """A percentage campaign that is open now. Every other shape is a keyword away."""

    class Meta:
        model = DiscountCode

    code = Sequence(lambda n: f"SPRING{n}")
    percent_off = Decimal("10.00")
    amount_off = None
    valid_from = LazyFunction(lambda: timezone.now() - timedelta(days=1))
    valid_until = LazyFunction(lambda: timezone.now() + timedelta(days=30))
    usage_limit = 100
    per_customer_limit = 1
    minimum_order_value = Decimal("0.00")


class DiscountRedemptionFactory(DjangoModelFactory[DiscountRedemption]):
    class Meta:
        model = DiscountRedemption

    discount_code = SubFactory(DiscountCodeFactory)
    order = SubFactory(OrderFactory)
    # The customer the order was placed by, not a second person: promotions.services
    # copies it off the order for the per-customer count, and a factory that drew an
    # unrelated account would let a test pass against data the checkout cannot produce.
    customer = LazyAttribute(lambda redemption: redemption.order.customer)
