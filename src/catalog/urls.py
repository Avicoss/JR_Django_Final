from django.urls import path

from catalog.views import ProductDetailView, ProductListView

app_name = "catalog"

urlpatterns = [
    path("products/", ProductListView.as_view(), name="product-list"),
    path("category/<slug:slug>/", ProductListView.as_view(), name="category"),
    path("product/<slug:slug>/", ProductDetailView.as_view(), name="product-detail"),
]
