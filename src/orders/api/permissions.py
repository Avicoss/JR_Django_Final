"""Whether the order an address names belongs to the customer asking about it.

orders.api.views.OrderViewSet scopes get_queryset() to the authenticated customer, so
an order that is not theirs is never fetched and this class never gets the chance to
refuse one. That is what it is for. The two answers protect different things and fail
separately: the queryset keeps somebody else's data out of the result set, and this
keeps the *action* off an object the caller does not own. A later change that widens
the queryset -- a support lookup, a staff view, a join added for a report -- then meets
a check that has been here since the resource was written, instead of one nobody
remembered to add back.
"""

from typing import Any

from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.views import APIView

from orders.models import Order


class IsOrderOwner(BasePermission):
    """The order named by the URL is the calling customer's own."""

    def has_object_permission(self, request: Request, view: APIView, obj: Any) -> bool:
        order: Order = obj
        return order.customer_id == request.user.pk
