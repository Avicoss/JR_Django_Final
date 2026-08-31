"""Settings shared by every environment. Values come from the environment only."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import environ
import structlog
from celery.schedules import crontab
from csp.constants import NONE, SELF

BASE_DIR = Path(__file__).resolve().parents[3]

env = environ.Env()
env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])
CSRF_TRUSTED_ORIGINS = env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])

AUTH_USER_MODEL = "users.User"

# The shop's name, in one place because it is rendered by every page title, the site
# header, the site footer, the OpenAPI document and the From line of every message the
# shop sends. It is a brand name: it is never passed through gettext and never becomes
# a msgid. "Fishing tackle shop" is what the shop sells, not what it is called, and
# stays where a description belongs -- the meta description and the home page.
SHOP_NAME = "KLEV"

INSTALLED_APPS = [
    "django_prometheus",
    # Ahead of django.contrib.admin: modeltranslation swaps the admin's forms and media
    # for its own, and the admin only picks that up if modeltranslation loaded first.
    "modeltranslation",
    # core.admin_site.ShopAdminConfig, not the plain app: it points AdminSite at this
    # shop's own subclass (ShopAdminSite, same module), where the analytics page of
    # task 6.2 is mounted, through Django's documented AdminConfig.default_site hook.
    "core.admin_site.ShopAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # For its two XML templates. The sites framework it can lean on is not
    # installed: the domain in a sitemap comes from the request instead, which is
    # the only answer that stays right behind a CDN and in every environment.
    "django.contrib.sitemaps",
    # Installed for its lookups rather than for models it has none of: the trigram
    # operators the catalogue search falls back to are registered in this app's ready().
    "django.contrib.postgres",
    "rest_framework",
    # Installed for its two tables, not for anything it serves: a refresh token that
    # has been rotated or signed out has to be refusable, and refusing it means having
    # written it down somewhere.
    "rest_framework_simplejwt.token_blacklist",
    "django_filters",
    "drf_spectacular",
    "django_celery_beat",
    "axes",
    # treebeard is an installed app only for its admin: the tree change list template
    # and the drag-and-drop assets are loaded from it.
    "treebeard",
    "core",
    "users",
    "catalog",
    "inventory",
    "orders",
    "cart",
    "payments",
    "reviews",
    "promotions",
]

MIDDLEWARE = [
    "django_prometheus.middleware.PrometheusBeforeMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "csp.middleware.CSPMiddleware",
    "axes.middleware.AxesMiddleware",
    "django_prometheus.middleware.PrometheusAfterMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "src" / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "django.template.context_processors.i18n",
                # base.html renders the category navigation in the header and the
                # footer, so it cannot depend on each view remembering to supply it:
                # the view that forgot would render an empty navigation and say nothing.
                "catalog.context_processors.storefront_categories",
                # Same reason: the canonical address and the hreflang links are
                # rendered by base.html for every page, and a view that forgot to
                # supply them would ship a page missing both and look fine.
                "catalog.seo.page_seo",
                # And again: the cart counter sits in the site header, so every page
                # that renders the header needs it and no view should have to remember.
                "cart.context_processors.cart_counter",
                # And again: the name in the header, the footer and every page title.
                # Read from one setting so that a template cannot spell it a second way.
                "core.context_processors.shop_name",
            ],
        },
    },
]

DATABASES = {"default": env.db("DATABASE_URL")}
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DJANGO_DB_CONN_MAX_AGE", default=60)

# Everything below is what PgBouncer in transaction mode costs, and it is set here
# rather than in production.py on purpose: development, the test suite and CI all
# run through the same pooler (docker-compose.yml, .github/workflows/ci.yml), so a
# setting that only production applied would be a setting nothing ever tested.
# Neither of these is a pooler-only precaution -- against PostgreSQL directly they
# give up an optimisation and change nothing else -- so there is no environment that
# wants them off, and therefore no switch to turn them off with.
#
# A transaction pooler hands the next transaction whichever server connection is
# free, so anything a connection remembers between transactions is remembered by the
# wrong one.
#
# psycopg 3 prepares a query server-side once it has seen the same text
# prepare_threshold (5) times, and names it on that server connection. The next
# execution lands wherever the pooler sends it and fails with
#   prepared statement "_pg3_0" does not exist
# -- intermittently, under load, once a code path is hot enough to have been prepared
# at all.
#
# This line is not what prevents that today, and saying otherwise would be worth
# nothing to the next reader: Django's psycopg 3 backend already overrides
# prepare_threshold to None, in get_connection_params, for this exact reason, and its
# default client-side binding never reaches psycopg's prepared-statement path at all.
# What the line does is state the value where OPTIONS is edited, so that adding
# server_side_binding here -- which is the one change that would arm the failure --
# happens next to the reason not to. tests/test_connection_pooling.py provokes the
# failure on a connection configured that way, and holds the real one to this.
DATABASES["default"]["OPTIONS"] = {"prepare_threshold": None}

# This one is load-bearing on its own: without it, QuerySet.iterator() declares a
# named cursor, the pooler moves the connection between chunks, and the next FETCH
# fails with
#   cursor "_django_curs_..." does not exist
# Django's documentation requires the setting with a transaction pooler. Iteration
# then buffers client side instead, which the two management commands using
# .iterator() (catalog.seed_catalog, core.seed_benchmark) can afford: neither streams
# a result set large enough to care.
DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"] = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REDIS_URL = env("REDIS_URL")

CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": f"{REDIS_URL}/1",
        "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"},
    },
    # Sessions live in their own database so that evicting cache entries under memory
    # pressure cannot log every customer out.
    "sessions": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": f"{REDIS_URL}/2",
        "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"},
    },
}

# The session carries the anonymous cart token (ADR 0002). A cache-only backend would
# orphan every anonymous cart on a Redis restart or eviction, so the database is the
# system of record and the cache is only the read path.
SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"
SESSION_CACHE_ALIAS = "sessions"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]

# A URL name, not a path: resolve_url() (called by login_required, LoginView and
# LogoutView on every request) reverses it itself, under whichever language is active
# for that request, so a customer who arrived in Russian is sent to
# /ru/account/login/ and not to a Ukrainian page. A lazy reverse_lazy() value was tried
# here first and reverted: it happened to also satisfy a test that compared
# str(settings.LOGIN_URL) against a redirect Location, but only because that
# comparison ran in the same thread right after a request had left "en" active as a
# leftover -- a coincidence, not a guarantee, and the kind of thing that stops being
# true the moment two requests interleave. The bare name has resolve_url() do the
# reversal at the one place it is supposed to happen: inside request handling, under
# that request's own language. checkout's @login_required (orders.views) is the
# reason this exists at all -- task 3.3 shipped a checkout an anonymous customer could
# reach but never pass, because nothing pointed LOGIN_URL anywhere.
LOGIN_URL = "users:login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "home"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# How many reverse proxies stand between a caller and this application, and the single
# source of truth for it: the throttles in core.ratelimit read it through DRF's
# NUM_PROXIES below, and django-axes reads the same answer through AXES_CLIENT_IP_CALLABLE.
# Zero is what Docker Compose runs, where a connection reaches the application directly.
#
# Wrong in either direction fails silently, which is why it is one number and not two.
# Too low and every customer behind the load balancer counts as one caller: they share
# every allowance below and the first few failed sign-ins shut all of them out. Too high
# and the caller chooses their own identity, because X-Forwarded-For is a request header
# like any other -- a bot sends a fresh one per request, and every limit here counts to
# one and starts again.
TRUSTED_PROXY_COUNT = env.int("DJANGO_TRUSTED_PROXY_COUNT", default=0)

AXES_FAILURE_LIMIT = env.int("AXES_FAILURE_LIMIT", default=5)
AXES_COOLOFF_TIME = env.int("AXES_COOLOFF_HOURS", default=1)
# Nested on purpose, and the nesting is the whole meaning: a list of names inside the
# list is one key made of all of them, so a lockout needs the same caller failing the
# same account. Flattened to ["ip_address", "username"] -- which is what a reader
# tidying this up would write -- axes treats the two as separate keys and ORs them, and
# five failures from one address against any accounts at all shut that address out for
# an hour. Ukrainian mobile carriers put thousands of real customers behind one CGNAT
# address, so among them five wrong passwords in an hour is not a risk but a certainty,
# and every one of those customers loses the shop. What caps the sheer volume from one
# address is the throttle instead (REST_FRAMEWORK below), which counts every attempt
# rather than only the failed ones and does not shut anybody out for an hour.
AXES_LOCKOUT_PARAMETERS = [["ip_address", "username"]]
# Django's own login form and the admin send the address under the key `username`,
# our form and the API will send it under `email`, and axes sees only the key it is
# told about: without this it records the attempt against no account at all and only
# the address limb of the lockout is left working.
AXES_USERNAME_CALLABLE = "users.auth.username_from_credentials"
# Axes resolves the caller's address on its own otherwise -- through django-ipware when
# that package is installed, from REMOTE_ADDR when it is not -- and neither route knows
# about TRUSTED_PROXY_COUNT. This gives the lockout counter and the throttles one answer.
AXES_CLIENT_IP_CALLABLE = "core.ratelimit.client_ip"
# And one refusal. Axes' own lockout answer is a text/plain sentence, sent to a browser
# and to an API client alike; core.ratelimit gives each of them the shape it can read.
AXES_LOCKOUT_CALLABLE = "core.ratelimit.lockout_response"

LANGUAGE_CODE = "uk"
LANGUAGES = [("uk", "Ukrainian"), ("ru", "Russian"), ("en", "English")]
LOCALE_PATHS = [BASE_DIR / "src" / "locale"]
# What an unfilled translated column falls back to (ADR 0005). A product card in the
# wrong language is readable, one with no name is not, so the fallback chain that
# MODELTRANSLATION_FALLBACK_LANGUAGES derives from this must never be empty.
MODELTRANSLATION_DEFAULT_LANGUAGE = "uk"
TIME_ZONE = "Europe/Kyiv"
USE_I18N = True
USE_TZ = True

# The shop sells in one currency, so a price is stored as a bare Decimal and is given
# its currency only where it becomes Money. A second currency would need a column on
# the variant, not a second value here.
SHOP_CURRENCY = "UAH"

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "src" / "static"]

STORAGES: dict[str, dict[str, Any]] = {
    "default": {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": env("AWS_STORAGE_BUCKET_NAME"),
            "endpoint_url": env("AWS_S3_ENDPOINT_URL", default=None),
            "region_name": env("AWS_S3_REGION_NAME", default="us-east-1"),
            "custom_domain": env("AWS_S3_CUSTOM_DOMAIN", default=None),
            "querystring_auth": False,
            "file_overwrite": False,
            "default_acl": None,
        },
    },
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

AWS_ACCESS_KEY_ID = env("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = env("AWS_SECRET_ACCESS_KEY")

EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = env("EMAIL_HOST")
EMAIL_PORT = env.int("EMAIL_PORT", default=25)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default=f"{SHOP_NAME} <shop@example.com>")
# Where orders.tasks.send_admin_order_notification writes. A shop with more than one
# person watching orders is a mailing list at this address, not a setting that grows a
# second name.
SHOP_ADMIN_EMAIL = env("SHOP_ADMIN_EMAIL", default="admin@example.com")

# Every other absolute link this project builds -- catalog.seo's canonical addresses,
# users.services._queue_reset_email's reset link -- is built from request.build_absolute_
# uri, which stays correct behind any host or CDN because it reads the request that is
# actually being served. cart.tasks.send_abandoned_cart_email has no request behind it:
# it runs from a schedule, publishing an outbox message a worker picks up on its own,
# sometimes hours after the browser that left the cart full has gone. There is nothing
# to read a host from, so the opt-out link in that one message is built against this
# instead.
SHOP_BASE_URL = env("SHOP_BASE_URL", default="http://localhost:8000")

CELERY_BROKER_URL = f"{REDIS_URL}/0"
CELERY_RESULT_BACKEND = f"{REDIS_URL}/0"
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TASK_TIME_LIMIT = 300
CELERY_TASK_SOFT_TIME_LIMIT = 240
CELERY_TIMEZONE = TIME_ZONE
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
# The outbox dispatcher publishes inside a transaction that holds row locks, so a broker
# that hangs instead of refusing would keep those locks and a connection for as long as
# it takes. These turn a hang into an ordinary publication error the dispatcher records.
CELERY_BROKER_TRANSPORT_OPTIONS = {"socket_timeout": 5, "socket_connect_timeout": 5}
CELERY_BEAT_SCHEDULE = {
    "dispatch-outbox": {"task": "core.dispatch_outbox", "schedule": 10.0},
    # Nightly and off-peak: it is a bulk delete over carts nobody is looking at, and
    # there is nothing to gain from running it while the shop is busy.
    "purge-abandoned-carts": {
        "task": "cart.purge_abandoned_carts",
        "schedule": crontab(hour=3, minute=30),
    },
    # Every minute, unlike the nightly cart purge: what this releases is stock the shop
    # is forbidden to sell while it is held, so the delay between the timeout expiring
    # and the goods returning to the shelf is time the shop is turning customers away.
    "expire-pending-orders": {"task": "orders.expire_pending_orders", "schedule": 60.0},
    # Every thirty minutes: nothing is lost by waiting, unlike the reservation above, so
    # there is no reason to run this once a minute. Thirty minutes is still a small slice
    # of the four-hour window a cart has to sit untouched before it qualifies at all
    # (ABANDONED_CART_EMAIL_WINDOW_HOURS), so a cart is never made to wait meaningfully
    # longer than that window for the run that actually queues its message.
    "send-abandoned-cart-emails": {
        "task": "cart.send_abandoned_cart_emails",
        "schedule": crontab(minute="*/30"),
    },
}

# A message that can never be published stays the oldest unpublished row and would head
# every batch forever, so delivery stops for everything behind it. After this many
# refusals the row is marked failed and leaves the dispatcher's queue for the admin.
OUTBOX_MAX_ATTEMPTS = env.int("OUTBOX_MAX_ATTEMPTS", default=10)

# How long an anonymous cart nobody has touched is kept before the nightly purge deletes
# it (ADR 0002). Long enough that a customer who comes back next weekend still finds
# what they left; carts belonging to an account are never swept, whatever this says.
ANONYMOUS_CART_RETENTION_DAYS = env.int("ANONYMOUS_CART_RETENTION_DAYS", default=30)

# How long an account's cart may sit untouched before it is written to about what it
# still holds (task 9.3). Long enough that somebody who wandered off to make tea is not
# chased two hours before their supper is even ready; short enough that the message
# still arrives while they remember what they were looking at. Unlike the retention
# window above, this cart is never deleted -- ADR 0002 keeps an account's cart standing
# forever -- so what this bounds is only when the one message it may ever receive fires.
ABANDONED_CART_EMAIL_WINDOW_HOURS = env.int("ABANDONED_CART_EMAIL_WINDOW_HOURS", default=4)

# How long an order may sit unpaid before the shop takes its stock reservation back and
# cancels it (ADR 0003). Long enough for a customer to finish a bank transfer or fetch a
# card from the next room; short enough that goods do not stay off the shelf all day
# because somebody closed the tab. The reservation is real stock nobody else can buy.
PENDING_ORDER_TIMEOUT_MINUTES = env.int("PENDING_ORDER_TIMEOUT_MINUTES", default=30)

# The active delivery driver (ADR 0006), read the way STORAGES and EMAIL_BACKEND are:
# an import path, so a Nova Poshta driver replacing the mock is a settings change and
# nothing in checkout has to move.
SHIPPING_PROVIDER = env("SHIPPING_PROVIDER", default="shipping.services.MockShippingProvider")
# Decimal(str), never Decimal(float): env() hands back a string, which is the one
# representation of a decimal number that never rounds on the way in.
SHIPPING_FREE_THRESHOLD = Decimal(env("SHIPPING_FREE_THRESHOLD_UAH", default="1500"))
# The one city the mock's courier fleet reaches. Spelled the way the storefront's own
# test fixtures and demo addresses spell it, in Latin script: a real carrier resolves a
# typed city against its own directory, which is exactly the lookup this mock does not
# attempt.
SHIPPING_COURIER_CITY = env("SHIPPING_COURIER_CITY", default="Kyiv")
SHIPPING_COURIER_FEE = Decimal(env("SHIPPING_COURIER_FEE_UAH", default="90"))
SHIPPING_CARRIER_BASE_FEE = Decimal(env("SHIPPING_CARRIER_BASE_FEE_UAH", default="70"))
SHIPPING_CARRIER_PER_ITEM_FEE = Decimal(env("SHIPPING_CARRIER_PER_ITEM_FEE_UAH", default="5"))

# The active payment driver (ADR 0006), read the same way SHIPPING_PROVIDER is.
PAYMENT_PROVIDER = env("PAYMENT_PROVIDER", default="payments.providers.MockPaymentProvider")
# What the webhook endpoint is locked with. It has no default on purpose, unlike every
# shipping value above: the endpoint is public and unauthenticated, so a secret the
# repository knows is the same as no secret at all, and an application that started
# without one would be one nobody noticed was open.
PAYMENT_WEBHOOK_SECRET = env("PAYMENT_WEBHOOK_SECRET")
# How far a notification's own timestamp may be from now before it is refused. Long
# enough for a gateway's retry and for clocks that disagree by a little; short enough
# that a correctly signed request captured once cannot be replayed tomorrow.
PAYMENT_WEBHOOK_TOLERANCE_SECONDS = env.int("PAYMENT_WEBHOOK_TOLERANCE_SECONDS", default=300)

REST_FRAMEWORK: dict[str, Any] = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    # Deny by default, and the direction matters more than the value: a resource added
    # later that forgets to declare permissions is closed rather than open, and it is
    # the public ones -- the catalogue, a product's published reviews -- that have to
    # say so out loud. Every resource declares its own class anyway; this is what
    # answers for the one that does not.
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # The one place a domain refusal -- InsufficientStock, EmptyCart, NotEligible, and
    # the rest -- becomes an API response, so no resource formats one by hand. Falls
    # back to DRF's own handler first, for its ValidationError, NotFound and the rest.
    "EXCEPTION_HANDLER": "core.api.exceptions.domain_exception_handler",
    # Which part of X-Forwarded-For a throttle may believe. See TRUSTED_PROXY_COUNT
    # above for what each direction of getting this wrong costs.
    "NUM_PROXIES": TRUSTED_PROXY_COUNT,
    # Per caller: the three doors that create accounts or hand out credentials, and the
    # two read endpoints that answer a question worth asking repeatedly. Deliberately
    # loose. Ukrainian
    # mobile carriers put a great many real customers behind one address, and a limit
    # that shuts a shared NAT out of registering is a worse failure than one a slow bot
    # gets through. What these stop is the flood -- thousands of accounts, a thousand
    # addresses tried against the sign-in, a mailbox buried under reset links it never
    # asked for -- not the patient attacker, whom django-axes and the password
    # validators answer instead.
    #
    # A scope is the name a core.ratelimit throttle class declares. One spelled
    # differently here is a rate nothing reads; one missing is ImproperlyConfigured on
    # the first request that would have been counted.
    "DEFAULT_THROTTLE_RATES": {
        "login": env("THROTTLE_LOGIN_RATE", default="20/min"),
        "registration": env("THROTTLE_REGISTRATION_RATE", default="10/hour"),
        "password-reset": env("THROTTLE_PASSWORD_RESET_RATE", default="5/hour"),
        # Two orders of magnitude looser than the rest, because it is not the same kind
        # of endpoint: it reads names out of the catalogue and fires on every keystroke,
        # so debounced typing through one search term must never trip it.
        "search-suggestions": env("THROTTLE_SEARCH_SUGGESTIONS_RATE", default="30/min"),
        # The checkout summary, which prices a discount code every time one is typed and
        # therefore answers whether a code exists. Bounds that answer rather than
        # removing it -- see core.ratelimit.CheckoutTotalsRateThrottle for why it cannot
        # be removed and what actually protects a private campaign. Sixty a minute is
        # well above a customer changing a delivery method and trying a code a few times.
        "checkout-totals": env("THROTTLE_CHECKOUT_TOTALS_RATE", default="60/min"),
    },
}

# JWT is for API clients only -- the storefront authenticates with a session, as the
# assignment asks -- and the pair is returned in the response body rather than in a
# cookie. A cookie would need CSRF protection of its own and would leave one request
# carrying two authentication schemes.
SIMPLE_JWT = {
    # Minutes, and deliberately few. An access token is verified from its signature and
    # never reaches the database, so nothing can call one back: signing out revokes the
    # refresh token, and an access token already issued stays valid until it expires.
    # This value is the length of that window.
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env.int("JWT_ACCESS_TOKEN_MINUTES", default=5)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env.int("JWT_REFRESH_TOKEN_DAYS", default=7)),
    # A refresh token is spent by using it: the reply carries a new one and the old one
    # goes on the blacklist, so a captured refresh token works at most once and the theft
    # shows up as the real client being refused. Without rotation there is nothing to
    # notice and nothing to revoke short of changing the signing key for everybody.
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    # So that the admin's "last login" means the same thing for an account that only
    # ever signs in through the API as for one that uses the storefront.
    "UPDATE_LAST_LOGIN": True,
}

# The one place the authorisation process is written down for an API client -- see
# ADR 0013, which this restates only as far as a client needs to act on it.
_API_DESCRIPTION = (
    "Authentication is a JSON Web Token pair, obtained by POSTing an address and a "
    "password to /api/users/login/ and sent back on every later request as "
    "`Authorization: Bearer <access>`.\n\n"
    "An access token is verified from its signature alone and never reaches the "
    "database, so nothing can revoke one already issued -- it simply works until it "
    "expires, five minutes after it was handed out. POST /api/users/refresh/ trades a "
    "refresh token for a new pair; the one spent is blacklisted in the same call, so "
    "each refresh token works once. POST /api/users/logout/ blacklists a refresh token "
    "outright."
)

SPECTACULAR_SETTINGS = {
    "TITLE": f"{SHOP_NAME} API",
    "DESCRIPTION": _API_DESCRIPTION,
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    # Off globally, but only one endpoint in the whole API is affected: PATCH
    # /api/cart/ is the sole PATCH here that takes a body at all, and CartView.patch is
    # a full replace of a line's quantity, not a partial update -- both sku and
    # quantity are read every time. The split "Patched*" component with every field
    # made optional describes a request this API refuses; the other PATCH,
    # /api/orders/<number>/, already declares request=None and generates no such
    # component either way.
    "COMPONENT_SPLIT_PATCH": False,
}

# Product photographs are served straight from object storage -- MinIO locally, a CDN in
# production -- so their origin is not this one and default-src would refuse them. Empty
# means "same origin only", which is what the test settings and a CI run want.
MEDIA_ORIGIN = env("DJANGO_MEDIA_ORIGIN", default="")

CONTENT_SECURITY_POLICY = {
    "DIRECTIVES": {
        "default-src": [SELF],
        # Spelled out rather than left to default-src so that loosening default-src
        # later cannot quietly hand scripts 'unsafe-eval'. Alpine is loaded as the CSP
        # build, which evaluates nothing, and htmx needs no eval either; there is
        # therefore no version of this shop in which script-src grows past 'self'.
        "script-src": [SELF],
        # Also 'self' only. htmx would inject a <style> element for its indicator rules
        # on boot, which this refuses, so base.html turns that off through the
        # htmx-config meta tag and storefront.css carries the two rules instead. Alpine
        # writes display through the CSSOM, which CSP does not govern.
        "style-src": [SELF],
        "img-src": [SELF, "data:", *([MEDIA_ORIGIN] if MEDIA_ORIGIN else [])],
        "font-src": [SELF],
        # No fallback to default-src exists for this one, so without it a form injected
        # into a page could post the customer's input anywhere.
        "form-action": [SELF],
        "object-src": [NONE],
        "frame-ancestors": [NONE],
        "base-uri": [SELF],
    },
}

SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

LOGGING: dict[str, Any] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "structured": {
            "()": structlog.stdlib.ProcessorFormatter,
            "processor": structlog.processors.JSONRenderer(),
        },
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "structured"},
    },
    "root": {"handlers": ["console"], "level": env("DJANGO_LOG_LEVEL", default="INFO")},
}

structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
    ],
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)
