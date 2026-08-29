from django.conf.urls.i18n import i18n_patterns
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from catalog.views import HomeView

urlpatterns = [
    path("admin/", admin.site.urls),
    # set_language, deliberately outside i18n_patterns: the view a customer leaves a
    # language through cannot itself sit behind that language's prefix, or the form
    # action would change every time the answer changes.
    path("i18n/", include("django.conf.urls.i18n")),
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
    prefix_default_language=True,
)
