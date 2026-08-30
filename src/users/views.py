"""Registration. Login, logout and password change are Django's stock views, wired up
in users.urls with this app's forms and templates -- nothing about them is specific
enough to this project to earn a view of its own.
"""

from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from users.forms import RegistrationForm
from users.services import register_user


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
