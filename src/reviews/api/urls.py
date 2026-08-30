from django.urls import path

from reviews.api.views import ProductReviewListCreateView

app_name = "reviews-api"

# Mounted at /api/products/ in config.urls, next to catalog.api.urls at the same
# prefix: techtask section 3.7 puts a product's reviews at /api/products/<id>/reviews/,
# and a review is reviews' own concern rather than the catalogue's.
urlpatterns = [
    path(
        "<int:product_id>/reviews/",
        ProductReviewListCreateView.as_view(),
        name="product-reviews",
    ),
]
