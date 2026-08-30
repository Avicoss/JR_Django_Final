"""Web forms for signing in and creating an account.

Neither form decides anything about the account itself -- that stays in
users.services and, for authentication, in Django's own backend. A form here only
validates what the browser sent and renames the one field Django's stock form and this
project's convention disagree about.
"""

from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.forms import AuthenticationForm, BaseUserCreationForm
from django.core.exceptions import ValidationError
from django.forms.models import construct_instance
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from users.models import User, canonical_email

# django-stubs types BaseUserCreationForm over the model it builds, but the class
# itself implements no __class_getitem__, so the parameter can only be written where
# the type checker is the only reader. The same shape orders.forms uses for its
# ModelForm.
if TYPE_CHECKING:
    _UserCreationForm = BaseUserCreationForm[User]
else:
    _UserCreationForm = BaseUserCreationForm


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
