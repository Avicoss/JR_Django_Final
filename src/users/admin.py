from typing import TYPE_CHECKING

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as StockUserAdmin
from django.utils.translation import gettext_lazy as _

from users.models import Address, User

if TYPE_CHECKING:
    # django-stubs models both classes as generic; the runtime classes are not
    # subscriptable.
    UserAdminBase = StockUserAdmin[User]
    AddressAdminBase = admin.ModelAdmin[Address]
else:
    UserAdminBase = StockUserAdmin
    AddressAdminBase = admin.ModelAdmin


@admin.register(User)
class UserAdmin(UserAdminBase):
    # Only the field layout of the stock admin is tied to AbstractUser. The creation
    # form, the password change view and the permission widgets are rebuilt against
    # whatever model the admin is registered for, so they are inherited unchanged.
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (_("Personal info"), {"fields": ("first_name", "last_name", "phone")}),
        (
            _("Permissions"),
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                ),
            },
        ),
        (_("Important dates"), {"fields": ("last_login", "created_at", "updated_at")}),
        (
            _("Abandoned cart emails"),
            {"fields": ("abandoned_cart_opt_out_at",)},
        ),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "usable_password", "password1", "password2"),
            },
        ),
    )
    list_display = ("email", "first_name", "last_name", "phone", "is_staff", "is_active")
    search_fields = ("email", "first_name", "last_name", "phone")
    ordering = ("email",)
    # abandoned_cart_opt_out_at is set from the opt-out link an abandoned-cart email
    # carries (users.services.opt_out_of_abandoned_cart_emails), never typed in here --
    # an administrator opting a customer out on their behalf is not the request this
    # column records.
    readonly_fields = ("last_login", "created_at", "updated_at", "abandoned_cart_opt_out_at")


@admin.register(Address)
class AddressAdmin(AddressAdminBase):
    list_display = ("recipient_name", "city", "street", "building", "user", "is_default")
    list_filter = ("is_default", "country")
    search_fields = ("recipient_name", "recipient_phone", "city", "street", "user__email")
    list_select_related = ("user",)
    autocomplete_fields = ("user",)
