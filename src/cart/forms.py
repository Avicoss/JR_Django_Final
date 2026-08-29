"""Validation of what a browser may say about a cart operation.

What it may say is which variant and how many. Which cart is being changed is never
part of it: that is decided from the session or from the authenticated user, in
cart.services, and no field here can influence it.
"""

from django import forms
from django.utils.translation import gettext_lazy as _

from catalog.models import ProductVariant


class CartLineForm(forms.Form):
    """The variant a cart operation acts on, named by SKU.

    Inactive variants are accepted on purpose. One can be sitting in a cart because it
    was withdrawn from the catalogue after it was added, and a customer has to be able
    to take it out again. Whether it may be added to or increased is a stock question,
    and cart.services answers it -- an inactive variant has nothing available.
    """

    # The annotation is quoted because ModelChoiceField carries its type parameter
    # only in the stubs; the class itself is not subscriptable at runtime.
    sku: "forms.ModelChoiceField[ProductVariant]" = forms.ModelChoiceField(
        queryset=ProductVariant.objects.select_related("product"),
        to_field_name="sku",
        error_messages={"invalid_choice": _("This item is no longer in the catalogue.")},
    )


class CartQuantityForm(CartLineForm):
    quantity = forms.IntegerField(min_value=1)
