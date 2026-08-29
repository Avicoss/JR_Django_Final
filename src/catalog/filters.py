"""Query-string filters and sort options for the catalogue listing."""

from typing import Any

from django import forms
from django.db.models import QuerySet
from django.http import QueryDict
from django.utils.translation import gettext_lazy as _

# Imported from the submodules rather than from the package root: the root re-exports
# them behind a conditional import of the REST framework integration, which mypy
# cannot follow in a package that ships no type information.
from django_filters.filters import (
    BooleanFilter,
    ChoiceFilter,
    ModelMultipleChoiceFilter,
    NumberFilter,
)
from django_filters.filterset import FilterSet

from catalog.models import Product
from catalog.selectors import DEFAULT_SORT, list_filter_brands, sort_catalog_products

# The keys are the ones catalog.selectors.CATALOG_SORTS orders by; the labels are what
# the customer picks from. test_every_sort_paginates_completely walks this list, so a
# key that stops matching the table of orderings fails the suite rather than the page.
SORT_CHOICES = [
    (DEFAULT_SORT, _("Newest first")),
    ("price_asc", _("Price: low to high")),
    ("price_desc", _("Price: high to low")),
    ("popular", _("Most popular")),
]


class ProductFilter(FilterSet):
    """Price range, brand and availability, plus the sort key.

    The category is deliberately not one of them: it has an address of its own,
    /category/<slug>/, and the listing is narrowed to its branch before this filter set
    is given the queryset.

    The price bounds are compared against the lowest active variant price, which is the
    figure the card shows. Comparing them against any variant instead would answer a
    search for 500-1000 with a product the same page then prints "from 400" on.
    """

    sort = ChoiceFilter(
        choices=SORT_CHOICES, method="apply_sort", label=_("Sort by"), empty_label=None
    )
    price_min = NumberFilter(
        field_name="min_price",
        lookup_expr="gte",
        label=_("Price from"),
        widget=forms.NumberInput(
            attrs={"inputmode": "numeric", "min": "0", "step": "1", "autocomplete": "off"}
        ),
    )
    price_max = NumberFilter(
        field_name="min_price",
        lookup_expr="lte",
        label=_("Price to"),
        widget=forms.NumberInput(
            attrs={"inputmode": "numeric", "min": "0", "step": "1", "autocomplete": "off"}
        ),
    )
    brand = ModelMultipleChoiceFilter(
        field_name="brand__slug",
        to_field_name="slug",
        queryset=list_filter_brands(),
        label=_("Brand"),
        widget=forms.CheckboxSelectMultiple,
        # A product points at one brand, so this join cannot multiply its row and the
        # DISTINCT django-filter would otherwise add has nothing to remove. It would not
        # be free: DISTINCT over a row carrying four subquery columns stops the
        # paginator's count from dropping them, and that count runs on every page.
        distinct=False,
    )
    in_stock = BooleanFilter(
        method="keep_only_in_stock", label=_("In stock only"), widget=forms.CheckboxInput
    )

    class Meta:
        model = Product
        fields: list[str] = []

    def __init__(self, data: QueryDict | None = None, **kwargs: Any) -> None:
        # An absent sort key is filled in rather than left to the queryset's own
        # ordering, so that the select always shows the ordering the page is really in
        # and a link a customer shares carries it.
        supplied = data.copy() if data is not None else QueryDict(mutable=True)
        supplied.setdefault("sort", DEFAULT_SORT)
        # FilterSet.__init__ carries no annotations, and untyped_calls_exclude does
        # not reach a call made through super(), only a direct one.
        super().__init__(supplied, **kwargs)  # type: ignore[no-untyped-call]

    def apply_sort(self, queryset: QuerySet[Product], name: str, value: str) -> QuerySet[Product]:
        return sort_catalog_products(queryset, value)

    def keep_only_in_stock(
        self, queryset: QuerySet[Product], name: str, value: bool
    ) -> QuerySet[Product]:
        # An unticked checkbox cleans to False, and False is not an empty value, so
        # django-filter would otherwise go and ask for the products that are sold out.
        if not value:
            return queryset
        # has_stock is annotated onto the queryset in list_catalog_products; the
        # django-stubs plugin resolves filter keywords against the model fields only.
        return queryset.filter(has_stock=True)  # type: ignore[misc]
