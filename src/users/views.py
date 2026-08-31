"""Signing in, registration, the request half of password reset, and a customer's edits
to their own profile and address book. Logout, password change and the confirm/complete
half of password reset are Django's stock views, wired up in users.urls with this
app's forms and templates -- nothing about them is specific enough to this project to
earn a view of its own.

Signing in was one of those until it needed a rate limit. Django's own LoginView still
does all of the work; login below is the check in front of it and nothing else.
"""

from typing import cast

from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordResetForm
from django.http import Http404, HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.shortcuts import redirect, render
from django.utils.translation import gettext
from django.views.decorators.http import require_http_methods, require_POST

from core.ratelimit import (
    LoginRateThrottle,
    PasswordResetRateThrottle,
    RegistrationRateThrottle,
    is_rate_limited,
    too_many_requests,
)
from users.forms import ADDRESS_FIELDS, AddressForm, LoginForm, ProfileForm, RegistrationForm
from users.models import Address, User
from users.selectors import get_customer_address, list_customer_addresses
from users.services import (
    create_address,
    delete_address,
    get_user_from_abandoned_cart_opt_out_link,
    opt_out_of_abandoned_cart_emails,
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


# Django's own sign-in view, built once and configured here rather than in users.urls
# because login below is what the urlconf now points at. The form, the redirect and the
# session it opens are all still LoginView's.
_sign_in = auth_views.LoginView.as_view(
    template_name="users/login.html",
    authentication_form=LoginForm,
)


def login(request: HttpRequest) -> HttpResponseBase:
    """Sign in, no faster than the shared allowance permits.

    Three protections meet at this address and each answers what the others cannot. The
    throttle here caps how many attempts one address may make, right or wrong, and counts
    into the same bucket as POST /api/users/login/, so the allowance cannot be spent twice
    by switching door. django-axes counts only failures, and only against the
    (address, account) pair, which stops one caller guessing one account's password
    without shutting out everybody else behind the same carrier NAT. The password
    validators decide what there is to guess.

    The gap all three leave is a botnet: many addresses, one account, a few guesses from
    each. Every caller stays under both limits and nothing here sees the shape of it.
    Closing it means counting failures per account across every address, which buys back
    exactly the lockout-as-denial-of-service AXES_LOCKOUT_PARAMETERS' pair key was chosen
    to avoid (ADR 0014), and is not built.

    GET is not counted: opening the page costs nothing, and a customer who mistypes their
    password twice should not lose the form as well.
    """
    if request.method == "POST" and is_rate_limited(request, LoginRateThrottle):
        return too_many_requests(request)
    return _sign_in(request)


@require_http_methods(["GET", "POST"])
def register(request: HttpRequest) -> HttpResponse:
    """Create an account from the web form, no faster than the shared allowance permits.

    Counted on the POST only: opening the page costs a customer nothing, and the bucket
    is the one POST /api/users/register/ counts against, so a caller cannot spend the
    allowance on one door and walk through the other.
    """
    if request.method == "POST":
        if is_rate_limited(request, RegistrationRateThrottle):
            return too_many_requests(request)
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

    Rate limited on the POST, more tightly than anything else here: every accepted
    request is mail this shop sends to an address a stranger chose, and an unlimited one
    is a mail cannon with the shop's own reputation behind it.
    """
    if request.method == "POST":
        if is_rate_limited(request, PasswordResetRateThrottle):
            return too_many_requests(request)
        form = PasswordResetForm(request.POST)
        if form.is_valid():
            request_password_reset(form.cleaned_data["email"], request)
            return redirect("users:password-reset-done")
    else:
        form = PasswordResetForm()
    return render(request, "users/password_reset.html", {"form": form})


def password_reset_done(request: HttpRequest) -> HttpResponse:
    return render(request, "users/password_reset_done.html")


@require_http_methods(["GET", "POST"])
def abandoned_cart_opt_out(request: HttpRequest, uidb64: str, token: str) -> HttpResponse:
    """The link an abandoned-cart email carries, followed by a customer who is not signed in.

    GET shows a confirmation rather than acting on the spot: an email client or a
    corporate mail gateway that prefetches links to scan them would otherwise opt a
    customer out on their behalf without them ever having clicked anything, and the
    same reason address_delete below refuses a GET applies here even though nothing
    this action does can be undone by clicking again.

    Rate limiting is deliberately absent, the same as password-reset-confirm's own
    view: the token is a salted hash a caller cannot feasibly guess, and every attempt
    this page could be asked to check is against one account named by the link itself,
    not a code shared across a whole campaign the way a discount code is.
    """
    user = get_user_from_abandoned_cart_opt_out_link(uidb64, token)
    if request.method == "POST" and user is not None:
        opt_out_of_abandoned_cart_emails(user)
        return redirect("users:abandoned-cart-opt-out-done")
    return render(request, "users/abandoned_cart_opt_out.html", {"validlink": user is not None})


def abandoned_cart_opt_out_done(request: HttpRequest) -> HttpResponse:
    return render(request, "users/abandoned_cart_opt_out_done.html")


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
