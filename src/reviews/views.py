"""Submitting a review. Reading them back happens on the product page, composed in by
reviews.templatetags.reviews_tags -- catalog never imports this app (see its note).
"""

from typing import cast

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext
from django.views.decorators.http import require_POST

from catalog.models import Product
from reviews.forms import ReviewForm
from reviews.services import AlreadyReviewed, NotEligible, create_review
from users.models import User


@login_required
@require_POST
def review_create(request: HttpRequest, slug: str) -> HttpResponse:
    """POST only, and never a link: this writes a row, so a link scanner must not.

    Always a redirect back to the product page, whatever happened -- there is no
    review-only page to render, and a customer who reloads the answer must not be
    re-posting the form.
    """
    product = get_object_or_404(Product.objects.active(), slug=slug)
    product_url = reverse("catalog:product-detail", kwargs={"slug": slug})
    form = ReviewForm(request.POST)
    if not form.is_valid():
        messages.error(request, gettext("Choose a rating from 1 to 5 and write a few words."))
        return redirect(product_url)
    customer = cast(User, request.user)
    try:
        create_review(
            customer=customer,
            product=product,
            rating=form.cleaned_data["rating"],
            body=form.cleaned_data["body"],
        )
    except NotEligible:
        messages.error(
            request,
            gettext("Only customers who have received this product may review it."),
        )
    except AlreadyReviewed:
        messages.info(request, gettext("You have already reviewed this product."))
    else:
        messages.success(request, gettext("Thank you. Your review is awaiting moderation."))
    return redirect(product_url)
