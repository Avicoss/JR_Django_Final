from django.conf.urls.i18n import i18n_patterns
from django.contrib import admin
from django.urls import include, path
from django.views.generic import TemplateView
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

urlpatterns = [
    path("admin/", admin.site.urls),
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
    # TODO(storefront-home): task 2.2 replaces this placeholder with the catalogue.
    path("", TemplateView.as_view(template_name="home.html"), name="home"),
    prefix_default_language=True,
)
