"""Moderation. A review is written by a customer, so nothing here rewrites its words --
only whether it is published, exactly the way orders.admin only ever moves a status.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from reviews.models import Review, ReviewStatus
from reviews.services import publish_review, reject_review

if TYPE_CHECKING:
    # django-stubs models ModelAdmin as generic; the runtime class is not subscriptable.
    ReviewAdminBase = admin.ModelAdmin[Review]
else:
    ReviewAdminBase = admin.ModelAdmin


@admin.register(Review)
class ReviewAdmin(ReviewAdminBase):
    """Where a review is read and moved between pending, published and rejected.

    Every field but status is read-only: a review is what a customer wrote, and the
    shop's only say over it is whether it shows. The two actions cover both directions,
    including pulling a review back that was published earlier -- the rating it
    contributed stops counting immediately, because catalog's rating is computed from
    published rows and never stored.
    """

    list_display = ("product", "customer", "rating", "status", "created_at")
    list_filter = ("status", "rating")
    search_fields = ("product__name", "customer__email", "body")
    list_select_related = ("product", "customer")
    date_hierarchy = "created_at"
    actions = ("publish_selected_reviews", "reject_selected_reviews")
    readonly_fields = (
        "product",
        "customer",
        "rating",
        "body",
        "status",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        # A review typed in here would carry no purchase behind it -- reviews come from
        # a customer who has received the product, checked in reviews.services.
        return False

    # Both actions ask for change_review rather than standing open to anyone who can see
    # the list, which is what an action with no permission of its own does. Every field
    # here is read-only, so changing a review means exactly one thing -- whether it is
    # published -- and asking for the permission that says so is what stops a role given
    # the list only to read it from moderating as well.
    @admin.action(description=_("Publish the selected reviews"), permissions=["change"])
    def publish_selected_reviews(self, request: HttpRequest, queryset: QuerySet[Review]) -> None:
        self._move(request, queryset, publish_review, ReviewStatus.PUBLISHED)

    @admin.action(description=_("Reject the selected reviews"), permissions=["change"])
    def reject_selected_reviews(self, request: HttpRequest, queryset: QuerySet[Review]) -> None:
        self._move(request, queryset, reject_review, ReviewStatus.REJECTED)

    def _move(
        self,
        request: HttpRequest,
        queryset: QuerySet[Review],
        move: Callable[[int], None],
        target: str,
    ) -> None:
        review_ids = list(queryset.exclude(status=target).values_list("pk", flat=True))
        for review_id in review_ids:
            move(review_id)
        self.message_user(
            request,
            ngettext("%(count)d review updated.", "%(count)d reviews updated.", len(review_ids))
            % {"count": len(review_ids)},
        )
