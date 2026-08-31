"""Account creation, password reset, and a customer's own edits to their profile and
address book. Nothing here decides who may sign in -- that is Django's own
authentication backend -- only whether a new account gets made, whether a reset link
goes out, and, below, what a signed-in customer may change about their own account.
"""

from dataclasses import asdict, dataclass

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.forms import PasswordResetForm
from django.contrib.auth.tokens import PasswordResetTokenGenerator, default_token_generator
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from core.services import enqueue_message
from users.models import Address, PasswordResetRequest, User, canonical_email

PASSWORD_RESET_TASK = "users.send_password_reset_email"


class _AbandonedCartOptOutTokenGenerator(PasswordResetTokenGenerator):
    """Verifies a one-click unsubscribe link the way default_token_generator verifies a
    password reset link, and deliberately not with default_token_generator itself: the
    two links authorise different, unrelated things, and a customer's password changing
    must not silently invalidate their opt-out link or the other way around.

    Folding abandoned_cart_opt_out_at into the hash rather than only the pk gives the
    link the same single-use property a password reset token gets from the password
    hash: the value that produced the token changes the moment it is used, so a link
    forwarded or clicked twice stops verifying after the first time instead of running
    the opt-out again for no visible effect.
    """

    key_salt = "cart.abandoned_cart_opt_out"

    def _make_hash_value(self, user: AbstractBaseUser, timestamp: int) -> str:
        # Typed against the base class's own AbstractBaseUser, which carries no
        # abandoned_cart_opt_out_at of its own -- this generator is only ever handed a
        # users.models.User in practice, the one concrete auth model this project has.
        opted_out_at = getattr(user, "abandoned_cart_opt_out_at", None)
        return f"{user.pk}{opted_out_at}{timestamp}"


_abandoned_cart_opt_out_token_generator = _AbandonedCartOptOutTokenGenerator()


def register_user(email: str, password: str) -> User | None:
    """Create the account, or do nothing if the address is already registered.

    Returns None on collision instead of raising or checking first: a filter().exists()
    ahead of the insert would leave a window between the check and the write for two
    concurrent registrations of the same address to both pass it, and the ORM has no
    way to lock a row that does not exist yet. Attempting the insert and catching the
    constraint docs/adr/0008 puts on the column is the only race-free way to ask.

    The caller -- users.views.register -- renders the same page whichever this
    returns. A distinguishable response here would be the exact account-existence leak
    task 4.0 is written to close.
    """
    try:
        with transaction.atomic():
            return User.objects.create_user(canonical_email(email), password)
    except IntegrityError:
        return None


def request_password_reset(email: str, request: HttpRequest) -> None:
    """Queue a reset email for every account this address matches, and say nothing back.

    Returns nothing on purpose: users.views.password_reset renders the same page
    whichever accounts this finds, the same way register_user's caller does above, and
    a distinguishable return value here would be an invitation to build the account-
    existence leak task 4.0 already closed once.

    Eligibility is entirely PasswordResetForm.get_users' own: active, a usable
    password, the address matched case-insensitively. Reimplementing that check here
    would be a second copy to keep in step with Django's, for no reason this project
    has -- what changes is only how the link is sent, not who is allowed to receive one.
    """
    for user in PasswordResetForm().get_users(email):
        _queue_reset_email(user, request)


def _queue_reset_email(user: User, request: HttpRequest) -> None:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    # Built now, from this request, and carried whole in the outbox payload: the
    # consumer runs in a worker with no request of its own, sometimes well after this
    # one has finished, and by then there is no second way to ask what host or scheme
    # the customer arrived on.
    reset_url = request.build_absolute_uri(
        reverse("users:password-reset-confirm", kwargs={"uidb64": uid, "token": token})
    )
    with transaction.atomic():
        reset_request = PasswordResetRequest.objects.create(user=user)
        enqueue_message(
            PASSWORD_RESET_TASK,
            {
                "request_id": reset_request.pk,
                "email": user.email,
                "reset_url": reset_url,
                # Captured here, in the request this customer's browser sent, rather
                # than read back in the worker that eventually sends the email: nothing
                # in that worker has a language of its own to be wrong in the customer's
                # favour, only one it would be a coincidence to get right.
                "language": translation.get_language(),
            },
        )


def build_abandoned_cart_opt_out_url(user: User) -> str:
    """The link a customer follows, without signing in, to stop abandoned-cart emails.

    Built the way _queue_reset_email above builds a password reset link, except there
    is no request to build it from: cart.tasks.send_abandoned_cart_email runs from a
    worker processing an outbox message, not from a view, so the host comes from
    settings.SHOP_BASE_URL rather than request.build_absolute_uri. The caller is
    responsible for the language this resolves to -- wrapping the call in
    translation.override the way cart.tasks already does for the message's own
    templates -- because i18n_patterns picks the address's language prefix from
    whatever is active, and nothing here has a request to read one from either.
    """
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = _abandoned_cart_opt_out_token_generator.make_token(user)
    path = reverse("users:abandoned-cart-opt-out", kwargs={"uidb64": uid, "token": token})
    return f"{settings.SHOP_BASE_URL.rstrip('/')}{path}"


def get_user_from_abandoned_cart_opt_out_link(uidb64: str, token: str) -> User | None:
    """The account an opt-out link names, or None if the link does not verify.

    The same two-step Django's own PasswordResetConfirmView takes internally: decode
    the id, then check the token against the account it names. A link that fails either
    step answers identically -- an account that does not exist and a token that does
    not verify are the same "this link no longer works" to whoever is holding it.
    """
    try:
        user = User.objects.get(pk=urlsafe_base64_decode(uidb64).decode())
    except (TypeError, ValueError, OverflowError, ValidationError, User.DoesNotExist):
        return None
    if not _abandoned_cart_opt_out_token_generator.check_token(user, token):
        return None
    return user


def opt_out_of_abandoned_cart_emails(user: User) -> None:
    """Stop the account from ever being written to about an abandoned cart again.

    The filter guards against the same double click that keyed the token's own single-
    use property above; a second call finds nothing to update and changes nothing.
    """
    User.objects.filter(pk=user.pk, abandoned_cart_opt_out_at__isnull=True).update(
        abandoned_cart_opt_out_at=timezone.now()
    )


def update_profile(customer: User, *, first_name: str, last_name: str, phone: str) -> None:
    """Save the name and phone a customer edited on their own profile page.

    Three explicit keyword parameters and deliberately no fourth for the email: ADR
    0008 makes the address the account's identity, its login and where order mail goes,
    and moving it needs a confirmation sent to the new address, which does not exist
    yet. There is no parameter here a caller could pass an email through even by
    accident.
    """
    customer.first_name = first_name
    customer.last_name = last_name
    customer.phone = phone
    customer.save(update_fields=["first_name", "last_name", "phone", "updated_at"])


@dataclass(frozen=True)
class AddressDetails:
    """One address book entry as the value object the address book service takes.

    The same trick orders.services.DeliveryDetails plays for checkout: today's profile
    page builds one from users.forms.AddressForm, and stage 5's address endpoint will
    build one from its serializer, and neither has to know the other's input shape.
    """

    recipient_name: str
    recipient_phone: str
    region: str
    city: str
    street: str
    building: str
    apartment: str
    postal_code: str


def create_address(customer: User, details: AddressDetails) -> Address:
    """Add one entry to a customer's address book, the default one if it is their first.

    Locked on the customer's own row rather than checked and then written: an address
    is not there yet for two concurrent "add my first address" requests to contend for,
    the same problem cart.services.lock_cart solves by locking the cart row before a
    line is added to it. Without the lock both requests can read no rows, both decide
    they are first, and the second loses to the database's own one_default_address_per_
    user constraint instead of simply not being the default.
    """
    with transaction.atomic():
        _lock_customer(customer)
        is_first_address = not Address.objects.filter(user=customer).exists()
        return Address.objects.create(user=customer, is_default=is_first_address, **asdict(details))


def update_address(address: Address, details: AddressDetails) -> None:
    """Save new details over an existing address book entry. is_default is untouched."""
    for field_name, value in asdict(details).items():
        setattr(address, field_name, value)
    address.save(update_fields=[*asdict(details).keys(), "updated_at"])


def delete_address(address: Address) -> None:
    """Remove one address book entry.

    Nothing reassigns is_default to another address afterwards -- that is a decision
    made once, here, rather than left implicit: an order never follows a foreign key
    back to this row (orders.models.Order keeps its own copy, task 1.5), so deleting an
    address used on a past order changes nothing about it. And a customer left with no
    default still gets a checkout that prefills correctly, from whichever address
    orders.selectors.checkout_initial finds first under Address.Meta.ordering -- the
    most recently added one when there is no default, same as a customer who has never
    marked one at all. Picking a new default automatically would be one more atomic
    operation to get right for a case the checkout already handles.
    """
    address.delete()


def set_default_address(customer: User, address: Address) -> None:
    """Make one address the default, and no address stays default besides it.

    Locked on the customer's row for the length of the swap, the same lock
    create_address takes: unsetting every other default and setting this one has to
    happen as one move a concurrent call cannot interleave with, or two customers'
    requests choosing two different addresses could both clear each other's flag and
    leave the account with none, or both race the partial unique index and leave one
    of them refused instead of simply queued behind the other.
    """
    with transaction.atomic():
        _lock_customer(customer)
        Address.objects.filter(user=customer, is_default=True).exclude(pk=address.pk).update(
            is_default=False
        )
        address.is_default = True
        address.save(update_fields=["is_default", "updated_at"])


def _lock_customer(customer: User) -> None:
    """Take the customer's own row lock, which every write to their address book queues
    behind, for the reason cart.services.lock_cart takes the cart's.
    """
    User.objects.select_for_update().get(pk=customer.pk)
