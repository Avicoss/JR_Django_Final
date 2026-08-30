"""Read queries over orders, and the one read the checkout form starts from."""

from typing import Any

from django.db.models import Count, QuerySet

from orders.models import Order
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
