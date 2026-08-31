from django.urls import path

from reviews.views import review_create

app_name = "reviews"

urlpatterns = [
    # Under the product's own address rather than a route of its own: the slug is what
    # names which product this review is about, the same identifier the product page
    # already carries.
    path("product/<slug:slug>/review/", review_create, name="create"),
]
