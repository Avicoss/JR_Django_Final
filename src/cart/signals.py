"""Login is where an anonymous cart becomes an account's cart.

Section 6 of the conventions prefers an explicit call to a signal, and this is a
deliberate exception to it. Logging in happens from more than one place -- the
storefront form, the admin, and the JWT endpoint of stage 5 -- and every one of them
ends in django.contrib.auth.login sending user_logged_in. An explicit call in the
storefront view would cover the storefront and quietly lose the cart everywhere else,
which is the failure this signal exists to prevent.

The handler is a two-line adapter on purpose. Everything the merge actually does lives
in cart.services.merge_anonymous_cart, where it can be called and tested without
manufacturing a login.
"""

from typing import Any

from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.http import HttpRequest

from cart.services import merge_anonymous_cart
from users.models import User


@receiver(user_logged_in, dispatch_uid="cart.merge_anonymous_cart_on_login")
def merge_anonymous_cart_on_login(
    sender: object, request: HttpRequest, user: User, **kwargs: Any
) -> None:
    merge_anonymous_cart(user, request.session)
