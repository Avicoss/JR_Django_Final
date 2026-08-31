"""Two endpoints with nothing in common: one a customer clicks, one a machine calls.

Neither decides anything about the money. The first turns a click into
`payments.services.start_payment` and follows the address it gets back; the second turns
an HTTP request into a verified notification and hands it to
`payments.services.record_payment_notification`, which is where the order is moved.
"""

from typing import cast

import structlog
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from orders.selectors import get_customer_order
from payments.ports import NotificationRejected
from payments.providers import get_payment_provider
from payments.services import record_payment_notification, start_payment
from users.models import User

logger = structlog.get_logger(__name__)


@login_required
@require_POST
def pay_order(request: HttpRequest, number: str) -> HttpResponse:
    """Open a payment for one of this customer's orders and follow the gateway.

    POST and not GET, though it only redirects: it asks a payment gateway to open an
    attempt, and a link a browser may prefetch is no place for that.
    """
    customer = cast(User, request.user)
    order = get_customer_order(customer, number)
    if order is None:
        # Somebody else's order and an order that does not exist answer identically, the
        # same as orders.views.order_detail. A 403 on the first would confirm the number.
        raise Http404
    if not order.is_awaiting_payment:
        # Already paid, or cancelled. Nothing to open an attempt for, and the order page
        # says which of the two it is.
        return redirect("orders:detail", number=order.number)
    intent = start_payment(
        order,
        return_url=request.build_absolute_uri(
            reverse("orders:detail", kwargs={"number": order.number})
        ),
    )
    return redirect(intent.redirect_url)


# The caller is a payment gateway, which holds no session and no CSRF token, so the
# token check has to come off. What replaces it is the signature the driver verifies
# over the raw request body: it is the only thing standing between this endpoint and
# anyone on the internet who knows an order number, which is why the driver checks it
# before the body is so much as parsed and refuses anything older than the replay
# window. Nothing here is reachable by a browser being made to submit a form -- a
# cross-site POST cannot carry the signature header, and without it this returns 400.
@csrf_exempt
@require_POST
def payment_webhook(request: HttpRequest) -> HttpResponse:
    """Verify a gateway's notification, hand it on, and answer.

    Only the driver refuses anything here, and only for the three things a caller can
    put right by sending a correct request: the signature, its age, and a body this
    driver can read. Every one of those answers alike, down to the byte -- until the
    signature has been checked the caller may be anybody, and an endpoint that said "no
    such order" to a stranger would be an oracle for which order numbers are real.

    Past the signature the caller is the gateway, because nobody else can produce one,
    and there is nothing left to leak. A notification that names no order of this shop,
    or an amount that is not the one owed, is therefore acknowledged rather than
    refused: it is recorded for a person to look at, and a 4xx would only buy an endless
    retry queue, because no repeat of the message can conjure up the order.
    """
    try:
        notification = get_payment_provider().parse_notification(
            # request.body and not request.POST: the signature covers the bytes that
            # arrived, and a payload Django had parsed and this view re-serialised would
            # be a different sequence of bytes that the sender never signed.
            body=request.body,
            headers=request.headers,
        )
    except NotificationRejected as rejection:
        # The one place the difference is written down, where a person can read it and
        # an attacker cannot. A rejected notification is either hostile traffic or a
        # gateway the shop has misconfigured, and both need a human eventually.
        logger.warning("payments.webhook_rejected", reason=type(rejection).__name__)
        return JsonResponse({"status": "rejected"}, status=400)
    record_payment_notification(notification)
    return JsonResponse({"status": "accepted"})
