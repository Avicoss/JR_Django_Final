from typing import TYPE_CHECKING

from django.contrib import admin

from core.models import OutboxMessage

if TYPE_CHECKING:
    # django-stubs models ModelAdmin as generic; the runtime class is not subscriptable.
    OutboxAdminBase = admin.ModelAdmin[OutboxMessage]
else:
    OutboxAdminBase = admin.ModelAdmin


@admin.register(OutboxMessage)
class OutboxMessageAdmin(OutboxAdminBase):
    list_display = (
        "task_name",
        "created_at",
        "published_at",
        "failed_at",
        "attempts",
        "last_error",
    )
    list_filter = (
        ("failed_at", admin.EmptyFieldListFilter),
        ("published_at", admin.EmptyFieldListFilter),
        "task_name",
    )
    search_fields = ("id", "task_name")
    ordering = ("-created_at",)
    readonly_fields = (
        "id",
        "task_name",
        "payload",
        "created_at",
        "updated_at",
        "published_at",
        "failed_at",
        "attempts",
        "last_error",
    )
