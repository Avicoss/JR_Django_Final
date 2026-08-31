from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from users.views import (
    abandoned_cart_opt_out,
    abandoned_cart_opt_out_done,
    account_home,
    address_book,
    address_create,
    address_delete,
    address_edit,
    address_set_default,
    login,
    password_reset,
    password_reset_done,
    profile_edit,
    register,
    register_done,
)

app_name = "users"

# Mounted at /account/ in config.urls, alongside catalog.techtask section 3.5 gives the
# whole personal cabinet that prefix; task 4.1 and 4.2 add the rest of it under the same
# root.
urlpatterns = [
    path("", account_home, name="account"),
    path("profile/", profile_edit, name="profile"),
    path("addresses/", address_book, name="address-book"),
    path("addresses/add/", address_create, name="address-create"),
    path("addresses/<int:pk>/edit/", address_edit, name="address-edit"),
    path("addresses/<int:pk>/delete/", address_delete, name="address-delete"),
    path("addresses/<int:pk>/default/", address_set_default, name="address-set-default"),
    # This app's own view, and only because signing in has to be rate limited: what it
    # wraps is Django's stock LoginView, configured in users.views next to the check.
    path("login/", login, name="login"),
    # Django 5's LogoutView only ever accepts POST (http_method_names = ["post",
    # "options"]); a GET to this address answers 405, not a logout. LOGOUT_REDIRECT_URL
    # sends a successful one straight to the storefront, so no template is rendered.
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("register/", register, name="register"),
    path("register/done/", register_done, name="register-done"),
    path(
        "password/change/",
        auth_views.PasswordChangeView.as_view(
            template_name="users/password_change.html",
            success_url=reverse_lazy("users:password-change-done"),
        ),
        name="password-change",
    ),
    path(
        "password/change/done/",
        auth_views.PasswordChangeDoneView.as_view(
            template_name="users/password_change_done.html",
        ),
        name="password-change-done",
    ),
    # The request step is this app's own view, wired to send its link through the
    # outbox (users.services.request_password_reset); the confirm and complete steps
    # are Django's stock views unmodified, because nothing about verifying a token or
    # saving the new password is specific to this project.
    path("password/reset/", password_reset, name="password-reset"),
    path("password/reset/done/", password_reset_done, name="password-reset-done"),
    path(
        "password/reset/confirm/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(
            template_name="users/password_reset_confirm.html",
            success_url=reverse_lazy("users:password-reset-complete"),
        ),
        name="password-reset-confirm",
    ),
    path(
        "password/reset/complete/",
        auth_views.PasswordResetCompleteView.as_view(
            template_name="users/password_reset_complete.html",
        ),
        name="password-reset-complete",
    ),
    # Followed from an abandoned-cart email (task 9.3), by a customer who is not signed
    # in and may never have been. Under account/ rather than under cart/ because what it
    # changes -- users.User.abandoned_cart_opt_out_at -- is a preference of the account,
    # not of any one cart.
    path(
        "abandoned-cart-emails/opt-out/<uidb64>/<token>/",
        abandoned_cart_opt_out,
        name="abandoned-cart-opt-out",
    ),
    path(
        "abandoned-cart-emails/opt-out/done/",
        abandoned_cart_opt_out_done,
        name="abandoned-cart-opt-out-done",
    ),
]
