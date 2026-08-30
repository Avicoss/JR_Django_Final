"""Registration and the request half of password reset. Login, logout, password change
and the confirm/complete half of password reset are Django's stock views, wired up in
users.urls with this app's forms and templates -- nothing about them is specific enough
to this project to earn a view of its own.
"""

from typing import cast

from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordResetForm
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from users.forms import RegistrationForm
from users.models import User
from users.services import register_user, request_password_reset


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
