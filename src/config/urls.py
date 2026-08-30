from django.conf.urls.i18n import i18n_patterns
from django.contrib import admin
from django.contrib.sitemaps import views as sitemap_views
from django.urls import include, path
from django.views.generic import TemplateView
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from catalog.sitemaps import STOREFRONT_SITEMAPS
from catalog.views import HomeView
from payments.views import payment_webhook

urlpatterns = [
    path("admin/", admin.site.urls),
    # Outside i18n_patterns, like the two documents below: the caller is a payment
    # gateway configured with one fixed address, it sends no Accept-Language and it
    # would not follow the redirect a language prefix needs. A redirect would also lose
    # the POST body, which is the request.
    path("payments/webhook/", payment_webhook, name="payment-webhook"),
    # Both outside i18n_patterns. A sitemap is one document covering every language --
    # it names the three versions of an address as alternates of each other -- and
    # robots.txt has one home a crawler looks for, at the root and nowhere else.
    path("robots.txt", TemplateView.as_view(template_name="robots.txt", content_type="text/plain")),
    path("sitemap.xml", sitemap_views.index, {"sitemaps": STOREFRONT_SITEMAPS}, name="sitemap"),
    # The name is the one django.contrib.sitemaps.views.index reverses to build the
    # links inside the index, including the ?p=N pages of a section too large for one
    # file. It is not ours to choose.
    path(
        "sitemap-<section>.xml",
        sitemap_views.sitemap,
        {"sitemaps": STOREFRONT_SITEMAPS},
        name="django.contrib.sitemaps.views.sitemap",
    ),
    # set_language, deliberately outside i18n_patterns: the view a customer leaves a
    # language through cannot itself sit behind that language's prefix, or the form
    # action would change every time the answer changes.
    path("i18n/", include("django.conf.urls.i18n")),
    # Outside i18n_patterns, like the schema below it: an API client asks for a
    # language in Accept-Language, and a redirect to a prefixed address would lose
    # the body of the POST that carries the credentials.
    path("api/users/", include("users.api.urls")),
    # Two includes at the same prefix: catalog.api.urls answers the product list and
    # detail, reviews.api.urls answers the nested /reviews/ techtask 3.7 hangs off a
    # product. A review is reviews' own module, not the catalogue's, so the two stay
    # separate urlconfs rather than one urls.py speaking for both apps.
    path("api/products/", include("catalog.api.urls")),
    path("api/products/", include("reviews.api.urls")),
    path("api/cart/", include("cart.api.urls")),
    path("api/orders/", include("orders.api.urls")),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    # TODO(observability): keep /metrics off the public ingress in the k8s manifests.
    path("", include("django_prometheus.urls")),
]

# Only the storefront is language-prefixed. The admin runs its own language selection,
# and an API client states the language it wants in Accept-Language rather than in the
# path. prefix_default_language=True keeps Ukrainian visible as /uk/ so that the root
# means one thing only: redirect to a language.
urlpatterns += i18n_patterns(
    path("", HomeView.as_view(), name="home"),
    path("", include("catalog.urls")),
    path("", include("cart.urls")),
    path("", include("orders.urls")),
    path("", include("payments.urls")),
    path("", include("reviews.urls")),
    path("account/", include("users.urls")),
    prefix_default_language=True,
)
