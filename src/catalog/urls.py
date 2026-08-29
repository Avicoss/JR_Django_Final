from django.urls import path

from catalog.views import (
    ProductDetailView,
    ProductListView,
    SearchResultsView,
    search_suggestions,
)

app_name = "catalog"

urlpatterns = [
    path("products/", ProductListView.as_view(), name="product-list"),
    path("category/<slug:slug>/", ProductListView.as_view(), name="category"),
    path("product/<slug:slug>/", ProductDetailView.as_view(), name="product-detail"),
    path("search/", SearchResultsView.as_view(), name="search"),
    path("search/suggestions/", search_suggestions, name="search-suggestions"),
]
