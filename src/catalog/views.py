"""Storefront views for the catalogue."""

from typing import Any

from django.views.generic import TemplateView

from catalog.selectors import count_active_products, list_newest_products

# Two full rows at the widest breakpoint. The catalogue listing with its filters and
# pagination is task 2.2; the home page only opens the door to it.
NEWEST_PRODUCTS_ON_HOME = 12


class HomeView(TemplateView):
    template_name = "home.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["products"] = list_newest_products(NEWEST_PRODUCTS_ON_HOME)
        context["product_count"] = count_active_products()
        return context
