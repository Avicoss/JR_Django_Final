"""Template context that base.html needs on every page, whichever view rendered it."""

from django.db.models import QuerySet
from django.http import HttpRequest

from catalog.models import Category
from catalog.selectors import list_storefront_categories


def storefront_categories(request: HttpRequest) -> dict[str, QuerySet[Category]]:
    """The category navigation rendered in the site header and the site footer.

    Returns the queryset unevaluated on purpose. This runs for every template render in
    the project, the admin and the error pages included, and only a page that actually
    iterates the navigation should pay for the query.
    """
    return {"storefront_categories": list_storefront_categories()}
