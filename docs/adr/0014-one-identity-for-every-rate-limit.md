# 14. One identity for every rate limit

Status: accepted (2026-08-31)

## Context

Four addresses in this shop are counted per caller: the sign-in, account registration,
the password reset request, and the catalogue's autocomplete. Two of them answer on both
the storefront and the API, and a third mechanism -- django-axes -- counts failed
sign-ins alongside the throttles.

Every one of those counts is only as good as the caller it is charged to, and every
library involved gets that wrong by default. DRF's `SimpleRateThrottle.get_ident` falls
back, when `NUM_PROXIES` is unset, to the whole of `X-Forwarded-For` joined together: a
header the caller writes, so a bot varying it draws a fresh allowance on every request.
django-axes resolves the address separately, through django-ipware when that package is
installed and from `REMOTE_ADDR` when it is not. django-ratelimit, which the autocomplete
used, reads `REMOTE_ADDR` and nothing else.

Three libraries, three answers, and the deployment's actual topology stated nowhere. Both
ways of being wrong are silent. Believe too little of the header and every customer behind
the load balancer is one caller, sharing one allowance and one lockout. Believe too much
and the caller names themselves, and every limit counts to one and starts again -- while
every test still passes and the schema still publishes its 429.

## Decision

`TRUSTED_PROXY_COUNT` is the single statement of how many reverse proxies stand in front
of this application. It is read from `DJANGO_TRUSTED_PROXY_COUNT`, defaults to 0 -- which
is what Docker Compose runs -- and feeds DRF's `NUM_PROXIES`. Nothing else in the project
states the topology.

Every per-caller limit resolves the caller through `core.ratelimit.client_ip`, which
delegates to DRF's own `get_ident`. Nothing reads `REMOTE_ADDR`, `X-Forwarded-For` or
django-ipware directly. django-axes is pointed at that same function through
`AXES_CLIENT_IP_CALLABLE`, which axes consults ahead of its own resolution, so the answer
holds whether or not ipware is ever installed. django-ratelimit is removed: a second
counting mechanism means a second identity rule, and the autocomplete now counts through
the same throttles as everything else.

The lockout key is the pair, `AXES_LOCKOUT_PARAMETERS = [["ip_address", "username"]]`.
A list of names nested inside the list is one key made of both, so a lockout needs the
same caller failing the same account. The flat form, which is what a reader tidying the
nesting away would write, makes them two independent keys.

Volume from one address is capped by the throttles rather than by the lockout, because a
throttle counts every request and expires in minutes while a lockout counts only failures
and holds for an hour.

## Consequences

A limit is countable against something the caller cannot choose, and the four limits, the
lockout counter and any limit added later all agree about who is asking, because they ask
the same function.

`TRUSTED_PROXY_COUNT` becomes a deployment fact that has to be correct, and being wrong
announces itself only as customers being refused or as an attack that never trips
anything. Whoever writes the Kubernetes manifests owns it.

Pairing the lockout key trades away a protection that was never wanted: five failures
from one address against any accounts no longer shut that address out. Ukrainian mobile
carriers put thousands of customers behind one CGNAT address, so five wrong passwords in
an hour among them is a certainty rather than a risk, and the flat key would have closed
the shop for all of them. What the pair leaves open is the volume, which the sign-in
throttle counts instead.

One attack is answered by none of this and is named rather than left to be discovered: a
botnet guessing one account slowly from many addresses. Each caller stays under the
throttle, each pair stays under the failure limit, and nothing correlates them. Counting
failures per account across every address would answer it and would buy back exactly the
lockout-as-denial-of-service the pair key exists to avoid; a decision either way is not
made here.

`production.py` sets `SECURE_PROXY_SSL_HEADER`, so it already believes `X-Forwarded-Proto`
from whoever sends it -- consistent with a `TRUSTED_PROXY_COUNT` of at least 1 and
inconsistent with 0. Nothing checks that the two agree, and a deployment that sets one
without the other is wrong in a way no check reports. Recording it here is deliberate: a
settings-time assertion is a decision about which of the two is authoritative, and that
decision belongs with the manifests rather than ahead of them.
