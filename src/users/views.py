"""Registration, the request half of password reset, and a customer's edits to their
own profile and address book. Login, logout, password change and the confirm/complete
half of password reset are Django's stock views, wired up in users.urls with this
app's forms and templates -- nothing about them is specific enough to this project to
earn a view of its own.
"""

from typing import cast

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordResetForm
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext
from django.views.decorators.http import require_http_methods, require_POST

from users.forms import ADDRESS_FIELDS, AddressForm, ProfileForm, RegistrationForm
from users.models import Address, User
from users.selectors import get_customer_address, list_customer_addresses
from users.services import (
    create_address,
    delete_address,
    register_user,
    request_password_reset,
    set_default_address,
    update_address,
    update_profile,
)


@login_required
def account_home(request: HttpRequest) -> HttpResponse:
    """The personal cabinet's own page: who is signed in, and where the rest of it is.

    Nothing here is a count or a summary of anything -- an order total or a last-order
    date would be a second reading of orders.selectors, kept in step with it by hand.
    The order history page linked below is the one place that already reads that data.
    """
    customer = cast(User, request.user)
    return render(request, "users/account.html", {"customer": customer})


@require_http_methods(["GET", "POST"])
def register(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = RegistrationForm(request.POST)
        if form.is_valid():
            # The account may or may not have been created; register_done reads the
            # same regardless; see users.services.register_user for why.
            register_user(form.cleaned_data["email"], form.cleaned_data["password1"])
            return redirect("users:register-done")
    else:
        form = RegistrationForm()
    return render(request, "users/register.html", {"form": form})


def register_done(request: HttpRequest) -> HttpResponse:
    return render(request, "users/register_done.html")


@require_http_methods(["GET", "POST"])
def password_reset(request: HttpRequest) -> HttpResponse:
    """Ask for an address and queue a reset link for whatever account matches it.

    Django's stock PasswordResetView is not used here: its form_valid() calls
    PasswordResetForm.save(), which sends the email inline over SMTP, which is exactly
    the synchronous send ADR 0004 exists to rule out. The form is Django's own
    unmodified -- only where the address it validates goes is different.
    """
    if request.method == "POST":
        form = PasswordResetForm(request.POST)
        if form.is_valid():
            request_password_reset(form.cleaned_data["email"], request)
            return redirect("users:password-reset-done")
    else:
        form = PasswordResetForm()
    return render(request, "users/password_reset.html", {"form": form})


def password_reset_done(request: HttpRequest) -> HttpResponse:
    return render(request, "users/password_reset_done.html")


@login_required
@require_http_methods(["GET", "POST"])
def profile_edit(request: HttpRequest) -> HttpResponse:
    customer = _customer_of(request)
    if request.method == "POST":
        form = ProfileForm(request.POST)
        if form.is_valid():
            update_profile(
                customer,
                first_name=form.cleaned_data["first_name"],
                last_name=form.cleaned_data["last_name"],
                phone=form.cleaned_data["phone"],
            )
            messages.success(request, gettext("Your profile has been updated."))
            return redirect("users:profile")
    else:
        form = ProfileForm(
            initial={
                "first_name": customer.first_name,
                "last_name": customer.last_name,
                "phone": customer.phone,
            }
        )
    return render(request, "users/profile.html", {"form": form, "customer": customer})


@login_required
def address_book(request: HttpRequest) -> HttpResponse:
    """The customer's own address book. Read-only: every state change below is POST."""
    addresses = list_customer_addresses(_customer_of(request))
    return render(request, "users/address_book.html", {"addresses": addresses})


@login_required
@require_http_methods(["GET", "POST"])
def address_create(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = AddressForm(request.POST)
        if form.is_valid():
            create_address(_customer_of(request), form.address_details())
            messages.success(request, gettext("Address added."))
            return redirect("users:address-book")
    else:
        form = AddressForm()
    return render(request, "users/address_form.html", {"form": form, "is_new": True})


@login_required
@require_http_methods(["GET", "POST"])
def address_edit(request: HttpRequest, pk: int) -> HttpResponse:
    address = _customers_address_or_404(request, pk)
    if request.method == "POST":
        form = AddressForm(request.POST)
        if form.is_valid():
            update_address(address, form.address_details())
            messages.success(request, gettext("Address updated."))
            return redirect("users:address-book")
    else:
        form = AddressForm(initial={name: getattr(address, name) for name in ADDRESS_FIELDS})
    return render(
        request, "users/address_form.html", {"form": form, "is_new": False, "address": address}
    )


@login_required
@require_POST
def address_delete(request: HttpRequest, pk: int) -> HttpResponse:
    """Remove one address book entry. POST only, and never a link: see the address book
    template for why -- this ends an address book entry, which no browser or link
    prefetcher may do by following an address.
    """
    address = _customers_address_or_404(request, pk)
    delete_address(address)
    messages.success(request, gettext("Address removed."))
    return redirect("users:address-book")


@login_required
@require_POST
def address_set_default(request: HttpRequest, pk: int) -> HttpResponse:
    address = _customers_address_or_404(request, pk)
    set_default_address(_customer_of(request), address)
    messages.success(request, gettext("Default address updated."))
    return redirect("users:address-book")


def _customers_address_or_404(request: HttpRequest, pk: int) -> Address:
    address = get_customer_address(_customer_of(request), pk)
    if address is None:
        # Somebody else's address and one that does not exist answer identically, the
        # same as orders.views.order_detail: a 403 on the first would confirm the id
        # is real.
        raise Http404
    return address


def _customer_of(request: HttpRequest) -> User:
    # login_required has already answered this; django-stubs types request.user for the
    # general case, where it may also be an AnonymousUser.
    return cast(User, request.user)
