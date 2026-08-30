"""What OPTIONS on an order tells the caller it may send.

SimpleMetadata.determine_actions describes PUT by calling the view's own
get_serializer(), which OrderViewSet.get_serializer_class() resolves to
OrderDetailSerializer whenever the action is not "create" or "list" -- including the
OPTIONS request itself, whose action is "metadata". That names every field of the
order for a verb that never reads a body: orders.api.views.OrderViewSet.update calls
cancel_unpaid_order and nothing else, the one transition PUT, PATCH and DELETE on an
order all mean.
"""

from typing import Any

from rest_framework.metadata import SimpleMetadata
from rest_framework.request import Request
from rest_framework.views import APIView


class OrderMetadata(SimpleMetadata):
    """PUT is described only where it is mapped to an action that reads a body.

    On this viewset PUT is only ever wired to "update", which is not one, so it is
    dropped outright; POST, wired to "create" on the list route, is untouched.
    """

    def determine_actions(self, request: Request, view: APIView) -> dict[str, Any]:
        actions = super().determine_actions(request, view)
        action_map = getattr(view, "action_map", {})
        return {
            method: fields
            for method, fields in actions.items()
            if action_map.get(method.lower()) != "update"
        }
