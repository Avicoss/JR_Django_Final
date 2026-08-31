"""Read queries scoped to the signed-in customer's own account."""

from django.db.models import QuerySet

from users.models import Address, User


def list_customer_addresses(customer: User) -> QuerySet[Address]:
    """One customer's address book, the default first -- Address.Meta.ordering already
    says so; this only scopes it to the one customer allowed to see it.
    """
    return Address.objects.filter(user=customer)


def get_customer_address(customer: User, pk: int) -> Address | None:
    """One customer's own address book entry.

    Scoped by customer in the query itself, the same as orders.selectors.get_customer_
    order: somebody else's address and one that does not exist answer identically, and
    there is no version of this that reads across customers and narrows afterwards.
    """
    return Address.objects.filter(user=customer, pk=pk).first()
