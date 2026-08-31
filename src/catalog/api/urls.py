from django.urls import path

from catalog.api.views import ProductViewSet

app_name = "catalog-api"

# Mounted at /api/products/ in config.urls, alongside reviews.api.urls at the same
# prefix -- techtask section 3.7 names both under /api/products/, and the two stay
# separate modules because a review is not the catalogue's concern (see reviews.api).
urlpatterns = [
    path("", ProductViewSet.as_view({"get": "list"}), name="product-list"),
    path("<int:pk>/", ProductViewSet.as_view({"get": "retrieve"}), name="product-detail"),
]
