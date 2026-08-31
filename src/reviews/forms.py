"""What a customer may say when leaving a review: a rating and a comment, nothing else.

Which product, which customer and whether they are allowed to are all decided before
this form is ever built (reviews.views.review_create), not by anything typed into it.
"""

from typing import TYPE_CHECKING

from django import forms
from django.utils.translation import gettext_lazy as _

from reviews.models import Review

if TYPE_CHECKING:
    # django-stubs types ModelForm over the model it builds, but the class itself
    # implements no __class_getitem__, so the parameter can only be written where the
    # type checker is the only reader -- the same shape orders.forms.CheckoutForm uses.
    _ReviewModelForm = forms.ModelForm[Review]
else:
    _ReviewModelForm = forms.ModelForm


class ReviewForm(_ReviewModelForm):
    class Meta:
        model = Review
        fields = ["rating", "body"]
        labels = {"rating": _("Rating"), "body": _("Your review")}
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}
