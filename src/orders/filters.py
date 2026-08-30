"""Query-string filters over one customer's order history."""

from django import forms
from django.utils.translation import gettext_lazy as _
from django_filters.filters import ChoiceFilter, DateFilter
from django_filters.filterset import FilterSet

from orders.models import Order, OrderStatus


class OrderHistoryFilter(FilterSet):
    """Status and placement date, over a queryset already scoped to one customer.

    The customer is not one of these fields: orders.selectors.list_customer_orders scopes
    the queryset to request.user before this filter set ever sees it, the same separation
    catalog.filters.ProductFilter keeps from the category it is handed.
    """

    status = ChoiceFilter(
        choices=OrderStatus.choices, label=_("Status"), empty_label=_("Any status")
    )
    placed_after = DateFilter(
        field_name="created_at",
        lookup_expr="date__gte",
        label=_("From"),
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    placed_before = DateFilter(
        field_name="created_at",
        lookup_expr="date__lte",
        label=_("To"),
        widget=forms.DateInput(attrs={"type": "date"}),
    )

    class Meta:
        model = Order
        fields: list[str] = []
