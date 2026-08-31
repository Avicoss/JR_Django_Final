from factory.declarations import LazyAttribute, Sequence, SubFactory
from factory.django import DjangoModelFactory

from orders.tests.factories import OrderFactory
from payments.models import Payment, PaymentStatus


class PaymentFactory(DjangoModelFactory[Payment]):
    class Meta:
        model = Payment

    order = SubFactory(OrderFactory)
    status = PaymentStatus.SUCCEEDED
    # Read off the order rather than fixed, because a payment for anything other than
    # the order's total is one the webhook would have refused to write.
    amount = LazyAttribute(lambda payment: payment.order.total_price)
    currency = LazyAttribute(lambda payment: payment.order.currency)
    provider_payment_id = Sequence(lambda index: f"mockpay_{index}")
    # Unique in the database, so a test that creates two payments must not have to think
    # about it.
    provider_event_id = Sequence(lambda index: f"evt_{index}")
    needs_manual_review = False
