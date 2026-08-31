"""The customer account. The email address is the login and it is unique ignoring case."""

from typing import Any, ClassVar

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.db.models.functions import Lower

from core.exceptions import InvariantViolation
from core.models import TimestampedModel


def canonical_email(email: str) -> str:
    """The one form an address is stored and compared in.

    A local part is case sensitive by RFC 5321 and case insensitive at every mailbox
    provider a customer of this shop actually uses. Keeping Angler@ and angler@ apart
    would give one person two accounts and split their orders between them.
    """
    return email.strip().lower()


class UserManager(BaseUserManager["User"]):
    def create_user(self, email: str, password: str | None = None, **extra_fields: Any) -> "User":
        if not email:
            raise InvariantViolation("A user cannot exist without an email address.")
        user = self.model(email=canonical_email(email), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(
        self, email: str, password: str | None = None, **extra_fields: Any
    ) -> "User":
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        if not (extra_fields["is_staff"] and extra_fields["is_superuser"]):
            raise InvariantViolation(
                "create_superuser cannot be asked for a user who is neither staff nor "
                "a superuser; use create_user for that."
            )
        return self.create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin, TimestampedModel):
    # unique=True carries the plain index that the login lookup uses, WHERE email = %s,
    # which an index over LOWER(email) cannot answer. The constraint below is what makes
    # two addresses differing only in case impossible even for a write that reached the
    # table without passing through save().
    email = models.EmailField(unique=True)
    first_name = models.CharField(max_length=150, blank=True)
    last_name = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    # Set once a customer follows the opt-out link an abandoned-cart email carries
    # (cart.tasks.send_abandoned_cart_email, users.services.opt_out_of_abandoned_cart_
    # emails), and never cleared automatically. Per account rather than per cart: a
    # cart is one row for the life of the account (ADR 0002), so a preference about
    # being written to about it belongs to the account the message was about, not to
    # the row that happened to be full when it opted out. Honoured by
    # cart.selectors.list_abandoned_cart_candidates, which is where a customer who
    # opted out stops being a candidate at all -- not by the consumer that would
    # otherwise still send to them and just discard the result.
    abandoned_cart_opt_out_at = models.DateTimeField(null=True, default=None)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("email"), name="user_email_ci_unique"),
        ]

    def __str__(self) -> str:
        return self.email

    def clean(self) -> None:
        super().clean()
        self.email = canonical_email(self.email)

    def save(self, *args: Any, **kwargs: Any) -> None:
        # clean() only runs where something calls full_clean(); a service that builds the
        # user itself must not be able to store a mixed-case address either.
        self.email = canonical_email(self.email)
        super().save(*args, **kwargs)


class Address(TimestampedModel):
    """An entry of the customer's address book. An order keeps its own copy of one."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="addresses"
    )
    recipient_name = models.CharField(max_length=150)
    recipient_phone = models.CharField(max_length=32)
    # ISO 3166-1 alpha-2: a carrier adapter is given a code, never a country name.
    country = models.CharField(max_length=2, default="UA")
    region = models.CharField(max_length=100)
    city = models.CharField(max_length=100)
    street = models.CharField(max_length=150)
    building = models.CharField(max_length=32)
    apartment = models.CharField(max_length=32, blank=True)
    postal_code = models.CharField(max_length=10)
    is_default = models.BooleanField(default=False)

    class Meta:
        # Every list of addresses - the account page, the checkout, the API - shows the
        # default one first. Without an order of its own a paginated list can repeat a
        # row on two pages and drop another one entirely.
        ordering = ["-is_default", "-created_at"]
        # Checkout reads the default address without asking which one it is, so a second
        # one is an ambiguity the table itself has to refuse.
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(is_default=True),
                name="one_default_address_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.postal_code} {self.city}, {self.street} {self.building}"


class PasswordResetRequest(TimestampedModel):
    """One "send me a reset link", kept only as the outbox consumer's idempotency anchor.

    The link itself -- uid, token, the built URL -- travels in the outbox payload
    instead of being rebuilt here, the same way an order's confirmation email reads the
    order's own snapshot rather than the catalogue: it has to read exactly as it did the
    moment the customer asked, not as of whenever the worker gets to it. This row holds
    nothing a reset needs; it exists so users.tasks.send_password_reset_email has
    something to check before sending and write after, since delivery is at-least-once
    (ADR 0004) and the same message can reach the consumer twice.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="password_reset_requests"
    )
    email_sent_at = models.DateTimeField(null=True, default=None)

    def __str__(self) -> str:
        return f"reset for {self.user_id}"
