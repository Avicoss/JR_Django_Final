"""How this project refuses a caller who is asking too often, and in one shape.

Two mechanisms count here and neither replaces the other. django-axes counts *failed*
sign-ins and shuts one account, or one address, out for a cool-off. The throttles below
count *every* request to the few endpoints that create an account or hand out
credentials, which is the flood axes cannot see: a caller trying one password against a
thousand different addresses leaves a thousand first failures and no lockout, and a bot
posting to the registration form is never counted at all, because creating an account
does not go through authenticate().

Both are keyed on the caller's address, and that key is the whole protection: a limit
counted against something the caller chooses is not a limit. X-Forwarded-For is an
ordinary request header, so a caller allowed to write their own gets a fresh allowance on
every request and every number below becomes decoration. How much of that header may be
believed is settings.TRUSTED_PROXY_COUNT, read here through DRF's own get_ident, and
django-axes is pointed at the same answer through AXES_CLIENT_IP_CALLABLE rather than
left to work it out separately.

One refusal, two audiences. Under /api/ a 429 carries the JSON body every other refusal
in this API carries -- a stable `code` and a `detail`, exactly what core.api.exceptions
builds -- whether it came from a throttle or from a lockout. Everywhere else it is a page
a customer can read.
"""

from typing import Any, cast

from axes.helpers import get_lockout_message
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from rest_framework.request import Request
from rest_framework.settings import api_settings
from rest_framework.throttling import BaseThrottle, SimpleRateThrottle
from rest_framework.views import APIView

# The two stable codes a client switches on. Both are 429 and they are deliberately not
# one code: a throttle says "you are asking too often and may retry shortly", a lockout
# says "this account is shut for a cool-off after repeated failures", and a client that
# retries has to be able to tell which of the two it is looking at.
THROTTLED = "throttled"
LOCKED_OUT = "locked_out"

TOO_MANY_REQUESTS = 429

# Every API address is mounted outside i18n_patterns (config.urls), so this prefix
# selects the whole API and nothing that renders a page.
_API_PREFIX = "/api/"

_REFUSAL_TEMPLATE = "429.html"


def client_ip(request: HttpRequest) -> str:
    """The address a limit is counted against. Read by axes through AXES_CLIENT_IP_CALLABLE.

    Delegates to DRF's own get_ident so that the throttles and the lockout counter cannot
    disagree about who is asking. Axes would otherwise answer this question for itself --
    from django-ipware when that package is installed, from REMOTE_ADDR when it is not --
    and neither answer knows what this deployment has standing in front of it.
    """
    # get_ident is annotated for a DRF Request and reads only .headers and .META, which a
    # plain HttpRequest has as well; axes calls this with the Django request.
    return BaseThrottle().get_ident(cast(Request, request))


class IdentityRateThrottle(SimpleRateThrottle):
    """Counts every request from one caller against a window kept in the cache.

    Not AnonRateThrottle, which stops counting as soon as a request carries a signed-in
    user: what these limits stand in front of is the door itself, and a caller holding a
    session or a token can flood it exactly as well as one holding neither.

    The count lives in the cache and nowhere else -- Redis in production, shared by every
    pod (ADR 0007). A limit held in the process would be one limit per worker.
    """

    def get_rate(self) -> str | None:
        # SimpleRateThrottle.THROTTLE_RATES is bound, when rest_framework.throttling is
        # imported, to the dict api_settings held at that moment. api_settings is rebuilt
        # on the setting_changed signal and that class attribute is not, so a rate a test
        # sets through the settings fixture would never be read.
        #
        # djangorestframework-stubs declares the rates as numbers; a rate is the string
        # SimpleRateThrottle.parse_rate splits on "/".
        self.THROTTLE_RATES = cast(dict[str, str | None], api_settings.DEFAULT_THROTTLE_RATES)
        return super().get_rate()

    def get_cache_key(self, request: Request, view: APIView) -> str:
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class LoginRateThrottle(IdentityRateThrottle):
    """Every sign-in attempt from one caller, right or wrong, on either door.

    POST /api/users/login/ and the storefront's own form share this scope and therefore
    share the count, for the reason registration does below.

    Distinct from what django-axes does to the same two addresses, and both stay. Axes
    counts only failures and only against one (address, account) pair, which stops
    somebody guessing one account's password; this counts everything from one address,
    which stops somebody working down a list of a thousand accounts, where no single pair
    ever reaches the failure limit. Neither sees the case they cannot: many addresses,
    one account, a few guesses each -- see users.views.login, where that gap is written
    down.
    """

    scope = "login"


class RegistrationRateThrottle(IdentityRateThrottle):
    """One bucket for both doors an account can be created through.

    POST /api/users/register/ and the storefront's own form share this scope and
    therefore share the count: a caller who spends the allowance on one is refused by the
    other. An API-only limit would be decorative while the same account-creation path
    stands open on the web form.
    """

    scope = "registration"


class PasswordResetRateThrottle(IdentityRateThrottle):
    """The storefront's reset request, which is mail this shop sends on a stranger's word.

    A DRF throttle class for a limit no DRF view enforces: what the class owns is the
    scope, the rate and the bucket, and is_rate_limited below is how a plain Django view
    reaches it. The API has no reset endpoint yet; when it grows one, it declares this
    class and inherits the count rather than starting a second one.
    """

    scope = "password-reset"


class SearchSuggestionsRateThrottle(IdentityRateThrottle):
    """The catalogue's autocomplete, which is unauthenticated and fires on a keystroke.

    The odd one out here -- it guards a read of the catalogue rather than a door -- and
    it counts through this mechanism anyway rather than a second one of its own, so that
    the address it counts against is the address everything else counts against.
    """

    scope = "search-suggestions"


class CheckoutTotalsRateThrottle(IdentityRateThrottle):
    """The checkout summary, which prices a discount code every time one is typed.

    The other read-guarding limit here, alongside the autocomplete, and it stands in
    front of something the autocomplete does not have: an answer that says whether a
    code exists. A caller who can post this endpoint a code and read back a discount
    can walk a code space until something sticks.

    What this buys is a bound, not a closed door, and the difference matters enough to
    write down. The discount is the signal: a response that told an attacker nothing
    about the code they typed would tell a customer nothing about the code they were
    given, and the whole point of the endpoint is to say. So the oracle cannot be
    removed, only made slow -- sixty a minute is far above a customer changing a
    delivery method and trying a code a few times, and far below anything useful for
    walking a code space. A campaign that must stay private is protected by a code
    nobody can guess, which is the shop's decision at the moment it creates one and not
    something this class can enforce; promotions.admin says so where that decision is
    made.
    """

    scope = "checkout-totals"


def is_rate_limited(request: HttpRequest, throttle: type[IdentityRateThrottle]) -> bool:
    """Count one storefront request against the same bucket the API endpoint uses.

    DRF's throttling never runs for a plain Django view, and the registration limit has
    to hold across both doors or it holds across neither. Calling the throttle class
    itself, rather than counting a second time here, is what makes the two counts one
    count: same cache key, same history, same clock.
    """
    # allow_request is annotated for a DRF Request and a view. It touches neither beyond
    # handing the request to get_cache_key above, which reads the address and ignores the
    # view; a plain HttpRequest carries everything that needs.
    return not throttle().allow_request(cast(Request, request), cast(APIView, None))


def too_many_requests(request: HttpRequest) -> HttpResponse:
    """The page a storefront caller over one of the limits above is answered with."""
    return render(request, _REFUSAL_TEMPLATE, status=TOO_MANY_REQUESTS)


def lockout_response(
    request: HttpRequest,
    original_response: HttpResponse | None = None,
    credentials: dict[str, Any] | None = None,
) -> HttpResponse:
    """What a locked-out caller is answered with. Read by axes through AXES_LOCKOUT_CALLABLE.

    Axes' own answer is a bare text/plain sentence, sent to a browser and to an API client
    alike: unreadable as a page and unparseable as an error. The two arguments after the
    request are axes' calling convention rather than this project's -- the response the
    view produced before the lockout was noticed, and the credentials that were tried.
    """
    if request.path.startswith(_API_PREFIX):
        return JsonResponse(
            {"code": LOCKED_OUT, "detail": get_lockout_message()}, status=TOO_MANY_REQUESTS
        )
    return too_many_requests(request)
