"""What a browser may say at the checkout: where the order goes, and which checkout it is.

What it may not say is who is buying, what is in the cart or what any of it costs. The
customer comes from the session, the lines come from their cart and the prices come from
the catalogue, and no field here can influence any of the three. The delivery method is
named by its code, the same as any other choice on this form; the price behind that code
is never carried here; orders.services.place_order looks it up itself. A discount code is
the same shape again: what arrives is the string the customer typed, and what it is worth
is decided by promotions.services under the code's row lock, never by this form.
"""

from dataclasses import fields
from typing import TYPE_CHECKING, Any, cast

from django import forms
from django.utils.translation import gettext_lazy as _

from orders.models import Order
from orders.services import DeliveryDetails
from shipping.services import get_shipping_provider

# One list, read twice: these are the form's fields and they are the value object the
# service is called with. Deriving the second from the first is what stops a field being
# added to the page and then quietly dropped on the way to the order.
DELIVERY_FIELDS = tuple(field.name for field in fields(DeliveryDetails))

# django-stubs types ModelForm over the model it builds, but the class itself implements
# no __class_getitem__, so the parameter can only be written where the type checker is
# the only reader. The same shape catalog.views uses for the generic views.
if TYPE_CHECKING:
    _OrderModelForm = forms.ModelForm[Order]
else:
    _OrderModelForm = forms.ModelForm


class CheckoutForm(_OrderModelForm):
    """The contact details and the delivery address, validated against the order's own columns.

    A ModelForm over Order that never saves one. The order is built by
    orders.services.place_order, inside the transaction that also reserves the stock, and
    a form is in no position to do that. What the model gives it is the lengths and the
    types of the columns the answers end up in, which a hand-written form would restate
    and then let drift.
    """

    # Drawn by the view when it renders the page, carried back by the browser, and the
    # whole of what makes a repeated submission return the first order instead of
    # placing a second. Hidden rather than absent: a value the server kept in the
    # session instead would be one value per session, and a customer with two tabs open
    # is placing two orders, not repeating one.
    idempotency_key = forms.CharField(
        max_length=64,
        widget=forms.HiddenInput,
        error_messages={"required": _("This checkout form has expired. Reload the page.")},
    )
    # Choices are drawn from the active driver in __init__, not listed here, so that a
    # method the mock stops offering -- or the Nova Poshta driver ADR 0006 anticipates,
    # with a different set entirely -- changes what this field accepts without a line of
    # this form's own code moving.
    shipping_method = forms.ChoiceField(label=_("Delivery method"), widget=forms.RadioSelect)
    # Optional, and validated nowhere near here. Whether a code exists, is open, has
    # uses left and covers this cart is one question with seven different answers, and
    # the only place that can answer it correctly is inside the transaction that places the
    # order -- so this field checks the length of the column and nothing else. A form
    # that tried would be a second copy of the rules, out of date the first time a
    # campaign was edited between rendering the page and submitting it.
    discount_code = forms.CharField(
        label=_("Discount code"),
        max_length=32,
        required=False,
        help_text=_("Leave empty if you do not have one."),
    )

    class Meta:
        model = Order
        fields = DELIVERY_FIELDS
        labels = {
            "contact_email": _("Email"),
            "contact_phone": _("Phone"),
            "recipient_name": _("Recipient"),
            "recipient_phone": _("Recipient phone"),
            "region": _("Region"),
            "city": _("City or village"),
            "street": _("Street"),
            "building": _("Building"),
            "apartment": _("Apartment"),
            "postal_code": _("Postal code"),
        }
        help_texts = {
            "contact_email": _("The order confirmation is sent here."),
            "apartment": _("Leave empty for a private house."),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        shipping_method_field = cast(forms.ChoiceField, self.fields["shipping_method"])
        shipping_method_field.choices = [
            (method.code, method.name) for method in get_shipping_provider().list_methods()
        ]
        # autocomplete tokens, so that a browser fills the address in the way the
        # customer has already taught it to. They belong on the widget rather than in
        # the template: the template renders whichever fields the form has.
        for field_name, token in _AUTOCOMPLETE.items():
            self.fields[field_name].widget.attrs["autocomplete"] = token
        # A telephone keypad on a phone, and no red underline under an address or an
        # index that no dictionary contains.
        for field_name in ("contact_phone", "recipient_phone"):
            self.fields[field_name].widget.input_type = "tel"
        self.fields["postal_code"].widget.attrs["inputmode"] = "numeric"
        for field_name in ("contact_email", "postal_code"):
            self.fields[field_name].widget.attrs["spellcheck"] = "false"

    def delivery_details(self) -> DeliveryDetails:
        """The validated answers as the value object the ordering service takes."""
        return DeliveryDetails(**{name: self.cleaned_data[name] for name in DELIVERY_FIELDS})


_AUTOCOMPLETE = {
    "contact_email": "email",
    "contact_phone": "tel",
    "recipient_name": "name",
    "recipient_phone": "tel",
    "region": "address-level1",
    "city": "address-level2",
    "street": "address-line1",
    "building": "address-line2",
    "apartment": "address-line3",
    "postal_code": "postal-code",
}
