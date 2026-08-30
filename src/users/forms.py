"""Web forms for signing in, creating an account, and editing what an account owns.

None of these forms decide anything about the account itself -- that stays in
users.services and, for authentication, in Django's own backend. A form here only
validates what the browser sent, renames the one field Django's stock form and this
project's convention disagree about, or -- for the profile and the address book --
gives the lengths and types a ModelForm reads off the model without ever saving one.
"""

from dataclasses import fields
from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.forms import AuthenticationForm, BaseUserCreationForm
from django.core.exceptions import ValidationError
from django.forms.models import construct_instance
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from users.models import Address, User, canonical_email
from users.services import AddressDetails

# django-stubs types BaseUserCreationForm over the model it builds, but the class
# itself implements no __class_getitem__, so the parameter can only be written where
# the type checker is the only reader. The same shape orders.forms uses for its
# ModelForm.
if TYPE_CHECKING:
    _UserCreationForm = BaseUserCreationForm[User]
    _ProfileForm = forms.ModelForm[User]
    _AddressForm = forms.ModelForm[Address]
else:
    _UserCreationForm = BaseUserCreationForm
    _ProfileForm = forms.ModelForm
    _AddressForm = forms.ModelForm


class LoginForm(AuthenticationForm):
    """AuthenticationForm with its login field renamed from `username` to `email`.

    UserModel.USERNAME_FIELD is already "email" (ADR 0008); Django's own form still
    calls the field "username" regardless, which is also one of the two keys
    django-axes falls back to (users.auth.username_from_credentials reads both "email"
    and "username"). A form that kept the stock name would still be charged correctly,
    but every other form in this project names the address field `email`, and there is
    no reason for the one that guards the door to be the exception.
    """

    def __init__(self, request: HttpRequest | None = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(request, *args, **kwargs)
        email_field = self.fields.pop("username")
        email_field.widget = forms.EmailInput(attrs={"autofocus": True, "autocomplete": "email"})
        email_field.label = _("Email")
        self.fields["email"] = email_field

    def clean(self) -> dict[str, Any]:
        email = self.cleaned_data.get("email")
        password = self.cleaned_data.get("password")
        if email is not None and password:
            # User.objects.get_by_natural_key() (from BaseUserManager, not overridden
            # for this model) matches the stored, already-lowercased column exactly, so
            # an address typed back with different capitalisation would otherwise be
            # told it does not exist. ADR 0008 makes the address one identity across
            # registration, login and lookup; this is the login half of that.
            email = canonical_email(email)
            self.cleaned_data["email"] = email
            self.user_cache = authenticate(self.request, username=email, password=password)
            if self.user_cache is None:
                raise self.get_invalid_login_error()
            self.confirm_login_allowed(self.user_cache)
        return self.cleaned_data


class RegistrationForm(_UserCreationForm):
    """Email and a confirmed password. Name and phone belong to checkout, not here.

    Deliberately does not tell a visitor that an address is already registered: see
    _post_clean below and users.services.register_user, which the view calls after
    is_valid() and which is where a collision is actually decided.
    """

    class Meta:
        model = User
        fields = ("email",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["email"].widget = forms.EmailInput(
            attrs={"autofocus": True, "autocomplete": "email"}
        )
        self.fields["email"].label = _("Email")

    def _post_clean(self) -> None:
        # Reimplements ModelForm._post_clean rather than calling it, because that
        # method's own validate_unique=False stops short: Model.full_clean() also runs
        # validate_constraints(), which checks user_email_ci_unique (ADR 0008)
        # independently and raises "Constraint ... is violated" the moment the address
        # is already registered -- a second, cruder way of saying the exact thing task
        # 4.0 forbids saying. Both checks are off here; register_user() is where a
        # collision gets decided, by attempting the insert and catching the constraint.
        # _get_validation_exclusions, _update_errors and validate_password_for_user are
        # real BaseModelForm / SetPasswordMixin methods that django-stubs does not
        # publish on its BaseUserCreationForm stub; there is no supported public hook
        # for turning validate_constraints off, so reimplementing the private method is
        # the documented way to reach it.
        exclude = self._get_validation_exclusions()  # type: ignore[attr-defined]
        try:
            self.instance = construct_instance(
                self, self.instance, self._meta.fields, self._meta.exclude
            )
        except ValidationError as error:
            self._update_errors(error)  # type: ignore[attr-defined]
        try:
            self.instance.full_clean(
                exclude=exclude, validate_unique=False, validate_constraints=False
            )
        except ValidationError as error:
            self._update_errors(error)  # type: ignore[attr-defined]
        self.validate_password_for_user(self.instance)  # type: ignore[attr-defined]


class ProfileForm(_ProfileForm):
    """Name and phone, the only account fields a customer edits from their own profile.

    Meta.fields deliberately does not name "email": ADR 0008 makes the address the
    account's identity, its login and where order mail goes, and moving it needs a
    confirmation sent to the new address, which this task does not build (see
    .workspace/STATE.md). A ModelForm reads only the fields it declares, so a POST body
    carrying an "email" key besides -- typed by hand or a script -- changes nothing
    users.services.update_profile ever sees.
    """

    class Meta:
        model = User
        fields = ("first_name", "last_name", "phone")
        labels = {
            "first_name": _("First name"),
            "last_name": _("Last name"),
            "phone": _("Phone"),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["first_name"].widget.attrs["autocomplete"] = "given-name"
        self.fields["last_name"].widget.attrs["autocomplete"] = "family-name"
        self.fields["phone"].widget.input_type = "tel"
        self.fields["phone"].widget.attrs["autocomplete"] = "tel"


# One list, read twice, the same trick orders.forms.CheckoutForm plays with
# DeliveryDetails: these are the form's fields and they are the value object
# users.services.create_address and update_address take. Deriving the second from the
# first is what stops a column being added to the model and quietly never reaching
# either the form or the service that saves it.
ADDRESS_FIELDS = tuple(field.name for field in fields(AddressDetails))


class AddressForm(_AddressForm):
    """One address book entry -- everything but who owns it and whether it is the default.

    A ModelForm over Address that never saves one, the same shape CheckoutForm takes
    over Order: what Meta.model gives it is the lengths and the types the columns
    already carry, not a save() this form is in no position to make. Ownership comes
    from the signed-in customer in the view, never from a field here, and is_default is
    changed only through its own action, users.views.address_set_default -- making one
    address the default un-defaults another, and that swap has to be the atomic,
    row-locked thing users.services.set_default_address does, not a checkbox a form
    could leave half applied.
    """

    class Meta:
        model = Address
        fields = ADDRESS_FIELDS
        labels = {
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
            "apartment": _("Leave empty for a private house."),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for field_name, token in _ADDRESS_AUTOCOMPLETE.items():
            self.fields[field_name].widget.attrs["autocomplete"] = token
        self.fields["recipient_phone"].widget.input_type = "tel"
        self.fields["postal_code"].widget.attrs["inputmode"] = "numeric"
        self.fields["postal_code"].widget.attrs["spellcheck"] = "false"

    def address_details(self) -> AddressDetails:
        """The validated answers as the value object the address book service takes."""
        return AddressDetails(**{name: self.cleaned_data[name] for name in ADDRESS_FIELDS})


_ADDRESS_AUTOCOMPLETE = {
    "recipient_name": "name",
    "recipient_phone": "tel",
    "region": "address-level1",
    "city": "address-level2",
    "street": "address-line1",
    "building": "address-line2",
    "apartment": "address-line3",
    "postal_code": "postal-code",
}
