"""The cart counter the site header renders on every page, whichever view rendered it."""

from typing import Any

from django.http import HttpRequest
from django.utils.functional import SimpleLazyObject

from cart.selectors import count_cart_items
from cart.services import get_cart


def cart_counter(request: HttpRequest) -> dict[str, Any]:
    """How many units the caller's cart holds, counted only if the page shows it.

    Lazy for the reason catalog.context_processors gives about the navigation: this runs
    for every template render in the project, the admin and the error pages included,
    and only a page that actually renders the counter should pay for the query.
    """
    return {
        "cart_item_count": SimpleLazyObject(
            lambda: count_cart_items(get_cart(getattr(request, "user", None), request.session))
        )
    }
