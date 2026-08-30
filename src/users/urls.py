from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from users.forms import LoginForm
from users.views import register, register_done

app_name = "users"

# Mounted at /account/ in config.urls, alongside catalog.techtask section 3.5 gives the
# whole personal cabinet that prefix; task 4.1 and 4.2 add the rest of it under the same
# root.
urlpatterns = [
    path(
        "login/",
        auth_views.LoginView.as_view(
            template_name="users/login.html",
            authentication_form=LoginForm,
        ),
        name="login",
    ),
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
]
