"""Account creation and password reset. Nothing here decides who may sign in -- that is
Django's own authentication backend -- only whether a new account gets made, and, below,
whether a reset link goes out.
"""

from django.contrib.auth.forms import PasswordResetForm
from django.contrib.auth.tokens import default_token_generator
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.urls import reverse
from django.utils import translation
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core.services import enqueue_message
from users.models import PasswordResetRequest, User, canonical_email

PASSWORD_RESET_TASK = "users.send_password_reset_email"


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
