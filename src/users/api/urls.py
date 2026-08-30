from django.urls import path
from rest_framework_simplejwt.views import TokenBlacklistView, TokenRefreshView

from users.api.views import LoginView, RegisterView

app_name = "users-api"

# Mounted at /api/users/ in config.urls. techtask section 3.7 names the first two
# addresses; the other two are the rest of the mechanism the same section asks for in
# prose ("access + refresh"), which is not a pair of tokens unless one of them can be
# exchanged and both can be given back.
urlpatterns = [
    path("register/", RegisterView.as_view(), name="register"),
    path("login/", LoginView.as_view(), name="login"),
    # Both of simplejwt's own views, unmodified. Refreshing rotates because
    # SIMPLE_JWT["ROTATE_REFRESH_TOKENS"] says so: the spent token is blacklisted and the
    # reply carries its replacement. Signing out blacklists the refresh token it is
    # given, which is the only half of a pair that can be revoked at all -- an access
    # token is checked against its signature and never reaches the database, so one
    # already issued stays valid until ACCESS_TOKEN_LIFETIME runs out.
    path("refresh/", TokenRefreshView.as_view(), name="refresh"),
    path("logout/", TokenBlacklistView.as_view(), name="logout"),
]
