"""Account creation. Nothing here decides who may sign in -- that is Django's own
authentication backend -- only whether a new account gets made.
"""

from django.db import IntegrityError, transaction

from users.models import User, canonical_email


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
