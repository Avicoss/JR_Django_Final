"""The shop's name, which base.html renders on every page whichever view rendered it."""

from django.conf import settings
from django.http import HttpRequest


def shop_name(request: HttpRequest) -> dict[str, str]:
    """The name in the site header, the site footer and every page title.

    Read from one setting rather than written into each template: it appears in a
    couple of dozen of them, and a name spelled a second way in one of them is the
    kind of defect nobody reports.
    """
    return {"shop_name": settings.SHOP_NAME}
