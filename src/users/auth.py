"""Who a login attempt is charged to. Read by django-axes through AXES_USERNAME_CALLABLE."""

from typing import Any

from django.http import HttpRequest

from users.models import canonical_email

CREDENTIAL_KEYS = ("email", "username")


def username_from_credentials(request: HttpRequest, credentials: dict[str, Any] | None) -> str:
    """The account a failed login is counted against, in one canonical spelling.

    Django's own login form and the admin authenticate under the key `username` while
    our form and the API pass the address under `email`, and axes only ever sees one of
    them. Without folding the case as well, an attacker walks around the failure limit
    by alternating Angler@ and angler@.
    """
    body = getattr(request, "data", None)
    if body is None:
        body = getattr(request, "POST", {})

    for source in (credentials or {}, body):
        for key in CREDENTIAL_KEYS:
            value = source.get(key)
            if value:
                return canonical_email(str(value))
    return ""
