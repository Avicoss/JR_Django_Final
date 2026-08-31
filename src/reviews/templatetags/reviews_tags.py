"""The reviews section of a product page, drawn onto it without catalog importing this
app.

catalog never imports orders or inventory either -- see the notes on ordered_quantity
in catalog.selectors and on stock in list_variants_with_stock -- so that the catalogue
keeps reading only its own models. A template tag is how a bounded app draws itself
onto a page it does not own, the same way base.html reaches cart and catalog.seo
through context processors declared in settings rather than through an import in
another app's view.
"""

from django.core.paginator import Paginator
from django.http import HttpRequest
from django.template import Library

from catalog.models import Product
from reviews.forms import ReviewForm
from reviews.selectors import get_customer_review, list_published_reviews
from reviews.services import can_review

register = Library()

# One screenful, the same reasoning orders.views.ORDERS_PER_PAGE gives: a list of
# reviews is read a handful at a time, not skimmed the way a catalogue grid is.
REVIEWS_PER_PAGE = 10
REVIEWS_PAGE_PARAM = "reviews_page"


@register.filter
def stars(rating: int) -> str:
    """A filled/empty star for each point of a 1..5 rating, for sighted readers only.

    The number next to it, not this string, is what a screen reader announces --
    reviews/partials/reviews_section.html marks this span aria-hidden and states the
    rating in words beside it.
    """
    return "★" * rating + "☆" * (5 - rating)


@register.inclusion_tag("reviews/partials/reviews_section.html")
def product_reviews(product: Product, request: HttpRequest) -> dict[str, object]:
    """Everything the product page's reviews section needs, in one call.

    product carries avg_rating and review_count already: catalog.selectors annotates
    them on the same queryset the page's own object comes from, so this tag spends no
    query recomputing what the page already fetched.
    """
    paginator = Paginator(list_published_reviews(product), REVIEWS_PER_PAGE)
    page_obj = paginator.get_page(request.GET.get(REVIEWS_PAGE_PARAM))

    customer = request.user if request.user.is_authenticated else None
    own_review = get_customer_review(customer, product) if customer is not None else None
    eligible = customer is not None and own_review is None and can_review(customer, product)
    return {
        "product": product,
        # {% querystring %} in reviews/partials/review_pagination.html reads this off
        # the context the same way it would off a full page render.
        "request": request,
        "page_obj": page_obj,
        "reviews_page_param": REVIEWS_PAGE_PARAM,
        "own_review": own_review,
        "review_form": ReviewForm() if eligible else None,
    }
