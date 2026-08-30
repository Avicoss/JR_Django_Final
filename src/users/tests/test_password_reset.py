"""Password reset, queued through the outbox (ADR 0004) instead of Django's own inline send.

The same non-disclosure rule task 4.0 wrote for registration applies here: the response
must not say whether the address has an account. What is new is the outbox half -- a
message is written only for an address that actually matched, the send is idempotent
under at-least-once delivery, and the link goes out in the language the customer was
using when they asked for it, not whatever the worker has active later.
"""

import re

import pytest
from django.core import mail
from django.test import Client
from django.utils import translation

from core.models import OutboxMessage
from users.models import PasswordResetRequest
from users.services import PASSWORD_RESET_TASK
from users.tasks import send_password_reset_email
from users.tests.factories import UserFactory

RESET_URL = "/en/account/password/reset/"

pytestmark = pytest.mark.django_db

_CSRF_TOKEN = re.compile(rb'name="csrfmiddlewaretoken" value="[^"]+"')


def _without_csrf_token(content: bytes) -> bytes:
    return _CSRF_TOKEN.sub(b"", content)


def test_requesting_a_reset_for_a_registered_address_queues_one_email(client: Client) -> None:
    user = UserFactory.create(email="angler@example.com")

    response = client.post(RESET_URL, {"email": "angler@example.com"})

    assert response.status_code == 302
    message = OutboxMessage.objects.get()
    assert message.task_name == PASSWORD_RESET_TASK
    assert message.payload["email"] == user.email
    assert message.payload["language"] == "en"
    assert "/account/password/reset/confirm/" in message.payload["reset_url"]
    assert message.published_at is None
    assert PasswordResetRequest.objects.get().user == user


def test_requesting_a_reset_for_an_unregistered_address_queues_nothing(client: Client) -> None:
    client.post(RESET_URL, {"email": "nobody@example.com"})

    assert not OutboxMessage.objects.exists()
    assert not PasswordResetRequest.objects.exists()


def test_the_response_does_not_reveal_whether_the_address_has_an_account(client: Client) -> None:
    UserFactory.create(email="angler@example.com")

    response_registered = client.post(RESET_URL, {"email": "angler@example.com"})
    response_unregistered = client.post(RESET_URL, {"email": "nobody@example.com"})

    assert response_registered.status_code == response_unregistered.status_code == 302
    assert response_registered["Location"] == response_unregistered["Location"]
    followed_registered = client.get(response_registered["Location"])
    followed_unregistered = client.get(response_unregistered["Location"])
    assert _without_csrf_token(followed_registered.content) == _without_csrf_token(
        followed_unregistered.content
    )


def test_a_user_with_no_usable_password_is_not_offered_a_reset(client: Client) -> None:
    # Django's own PasswordResetForm.get_users() excludes these; nothing here
    # reimplements that rule, only reuses it.
    user = UserFactory.create(email="social-login@example.com")
    user.set_unusable_password()
    user.save(update_fields=["password"])

    client.post(RESET_URL, {"email": "social-login@example.com"})

    assert not OutboxMessage.objects.exists()


def test_send_password_reset_email_delivers_the_link_that_was_queued(client: Client) -> None:
    UserFactory.create(email="angler@example.com")
    client.post(RESET_URL, {"email": "angler@example.com"})
    message = OutboxMessage.objects.get()

    send_password_reset_email(message_id=str(message.id), **message.payload)

    assert len(mail.outbox) == 1
    email = mail.outbox[0]
    assert email.to == ["angler@example.com"]
    assert message.payload["reset_url"] in email.body
    # The link the email carries actually works: it is not a string that merely looks
    # like one. The first GET redirects to a URL with the one-time token swapped out of
    # it -- Django's own defence against leaking the token through a Referer header --
    # so this follows that redirect the way a browser would.
    followed = client.get(message.payload["reset_url"], follow=True)
    assert followed.status_code == 200
    assert followed.context["validlink"] is True


def test_send_password_reset_email_delivered_twice_sends_one_email(client: Client) -> None:
    UserFactory.create(email="angler@example.com")
    client.post(RESET_URL, {"email": "angler@example.com"})
    message = OutboxMessage.objects.get()

    send_password_reset_email(message_id=str(message.id), **message.payload)
    send_password_reset_email(message_id=str(message.id), **message.payload)

    assert len(mail.outbox) == 1
    assert PasswordResetRequest.objects.get().email_sent_at is not None


def test_the_email_is_written_in_the_language_active_when_it_was_requested(
    client: Client,
) -> None:
    UserFactory.create(email="angler@example.com")
    client.post("/uk/account/password/reset/", {"email": "angler@example.com"})
    message = OutboxMessage.objects.get()
    assert message.payload["language"] == "uk"

    # The worker has "en" active, the way it would with no request having run in this
    # process. The email still comes out in Ukrainian, because the language travelled
    # in the payload rather than being read again here.
    with translation.override("en"):
        send_password_reset_email(message_id=str(message.id), **message.payload)

    assert len(mail.outbox) == 1
    assert "пароля" in mail.outbox[0].subject


def test_a_customer_can_set_a_new_password_through_the_queued_link(client: Client) -> None:
    user = UserFactory.create(email="angler@example.com")
    client.post(RESET_URL, {"email": "angler@example.com"})
    message = OutboxMessage.objects.get()
    reset_url = message.payload["reset_url"]

    followed = client.get(reset_url, follow=True)
    form_action_url = followed.request["PATH_INFO"]
    response = client.post(
        form_action_url,
        {"new_password1": "halibut-compass-42", "new_password2": "halibut-compass-42"},
    )

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.check_password("halibut-compass-42")


def test_a_used_link_no_longer_works(client: Client) -> None:
    UserFactory.create(email="angler@example.com")
    client.post(RESET_URL, {"email": "angler@example.com"})
    message = OutboxMessage.objects.get()
    reset_url = message.payload["reset_url"]
    followed = client.get(reset_url, follow=True)
    form_action_url = followed.request["PATH_INFO"]
    client.post(
        form_action_url,
        {"new_password1": "halibut-compass-42", "new_password2": "halibut-compass-42"},
    )

    # A fresh client: the session that stashed the one-time token belongs to the first
    # one, and this proves the link itself is spent rather than only this session's copy
    # of it.
    again = Client().get(reset_url, follow=True)

    assert again.context["validlink"] is False
