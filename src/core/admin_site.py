"""The shop's own admin site, in place of django.contrib.admin's default one.

Wired in through ShopAdminConfig.default_site below, the route Django documents for
replacing the site every existing @admin.register(...) decorates: admin.site is a lazy
proxy that resolves to whichever class default_site names the first time anything touches
it, so nothing about those registrations changes -- they land here instead of on Django's
own AdminSite, without a line of theirs being edited.

The analytics page (task 6.2) is added through get_urls() below rather than as a plain
path in config/urls.py ahead of admin.site.urls. A path there would answer exactly the
same request, but nothing would point a member of staff at it -- the whole reason for
mounting it on the site itself is the link this module also puts on the index page.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.contrib import admin
from django.contrib.admin.apps import AdminConfig
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import URLPattern, URLResolver, path
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

ANALYTICS_TEMPLATE = "admin/analytics.html"

# Held by nobody but a superuser: none of the three staff roles is given revenue, and
# this is where that is enforced rather than assumed. Declared on a model of its own
# (core.models.SalesReport) so that it is not one tick away from the order rights the
# warehouse legitimately holds. One name, read by the view below and by the index
# template through each_context, so the link cannot outlive the page it points at.
SALES_REPORT_PERMISSION = "core.view_sales_report"

# "Last 30 days" per task 6.2: today and the 29 days before it.
_DEFAULT_PERIOD_DAYS = 30


class ShopAdminConfig(AdminConfig):
    """Points django.contrib.admin's own app config at ShopAdminSite below.

    Named here rather than in core/apps.py on purpose: INSTALLED_APPS also lists the
    plain "core" entry for the core app itself, which makes Django scan core/apps.py
    for exactly one AppConfig subclass to use for it. AdminConfig sets default = True
    on itself so that django.contrib.admin can tell it apart from SimpleAdminConfig,
    and this class inherits that flag -- if it lived in core/apps.py too, both classes
    would appear as unrelated default candidates for the "core" entry's own scan and
    Django would refuse to start. INSTALLED_APPS names this class by its full dotted
    path, which is resolved directly and never scanned, so keeping it out of apps.py
    entirely is what avoids the collision instead of only hiding it.
    """

    default_site = "core.admin_site.ShopAdminSite"


class ShopAdminSite(admin.AdminSite):
    """Everything django.contrib.admin.sites.AdminSite already does, plus analytics."""

    # Extends admin/index.html rather than replacing it, so upgrading Django's own
    # dashboard costs nothing here; see the template itself for why it cannot simply be
    # named "admin/index.html" and use {% extends %} on that name.
    index_template = "admin/shop_index.html"

    def get_urls(self) -> list[URLPattern | URLResolver]:
        urls: list[URLPattern | URLResolver] = [
            path("analytics/", self.admin_view(self.analytics_view), name="analytics"),
        ]
        return urls + super().get_urls()

    def each_context(self, request: HttpRequest) -> dict[str, Any]:
        context = super().each_context(request)
        # The index template hides the analytics link on this and analytics_view refuses
        # on the same expression, so a link that leads to a refusal cannot be rendered.
        # A page a person cannot open is better left unmentioned than shown and denied.
        context["has_sales_report_permission"] = request.user.has_perm(SALES_REPORT_PERMISSION)
        return context

    def analytics_view(self, request: HttpRequest) -> HttpResponse:
        """Revenue, order count, average order value, top products and a daily series.

        admin_view() has already asked has_permission() for is_active and is_staff, which
        is what every page on this site needs to be looked at and no longer enough for
        this one: turnover, average order value and the products that sell are the shop's
        commercial position, and a catalogue editor is staff. PermissionDenied rather
        than a redirect or an empty report -- a staff member who may not read this should
        be told no, not handed a page that looks broken.

        No query is built here -- every figure comes from orders.selectors, already
        aggregated in the database; this only turns a date range into three calls and a
        template.

        The import below is deferred rather than sitting at the top of the module with
        the rest: ShopAdminConfig.default_site names this module by its dotted path,
        and INSTALLED_APPS resolves that name while still working through the apps
        ahead of "orders" in the list, well before orders.models -- imported by
        orders.selectors -- is safe to load. Nothing calls this method that early;
        deferring the import to here is what keeps the two facts from colliding.
        """
        if not request.user.has_perm(SALES_REPORT_PERMISSION):
            raise PermissionDenied

        from orders.selectors import (
            get_analytics_summary,
            list_daily_order_figures,
            list_top_products,
        )

        date_from, date_to = _parse_period(request)
        daily_figures = list_daily_order_figures(date_from, date_to)
        context = {
            **self.each_context(request),
            "title": _("Sales analytics"),
            "date_from": date_from,
            "date_to": date_to,
            "summary": get_analytics_summary(date_from, date_to),
            "top_products": list(list_top_products(date_from, date_to)),
            "daily_figures": daily_figures,
            # The one figure the template needs and the selector has no reason to
            # compute: how tall the tallest bar is. A max() over the period's own
            # length -- the same list list_daily_order_figures already built, not a
            # second query -- is what turns each day's revenue into a bar height in
            # {% widthratio %} without an inline style CSP would silently drop (ADR
            # 0011 closes style-src the same way it closes script-src).
            "max_daily_revenue": max(
                (row.revenue for row in daily_figures), default=Decimal("0.00")
            ),
        }
        return render(request, ANALYTICS_TEMPLATE, context)


def _parse_period(request: HttpRequest) -> tuple[date, date]:
    """The period from ?placed_after=&placed_before=, or the last 30 days.

    The same two query-string names orders.filters.OrderHistoryFilter already answers
    to on the customer's own order history, so one vocabulary covers both pages. A
    value that is missing, malformed, or puts the end before the start falls back to
    the default silently -- a link somebody mistyped or shared half-finished should
    show a report, not a 500.
    """
    today = timezone.localdate()
    default_from = today - timedelta(days=_DEFAULT_PERIOD_DAYS - 1)
    date_from = _parse_date(request.GET.get("placed_after")) or default_from
    date_to = _parse_date(request.GET.get("placed_before")) or today
    if date_from > date_to:
        return default_from, today
    return date_from, date_to


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None
