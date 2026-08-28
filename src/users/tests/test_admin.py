import pytest
from django.test import Client
from django.urls import reverse

from users.models import User
from users.tests.factories import UserFactory


@pytest.mark.django_db
def test_the_user_list_opens(admin_client: Client) -> None:
    response = admin_client.get(reverse("admin:users_user_changelist"))

    assert response.status_code == 200


@pytest.mark.django_db
def test_the_user_change_page_opens(admin_client: Client) -> None:
    user = UserFactory.create()

    response = admin_client.get(reverse("admin:users_user_change", args=[user.pk]))

    assert response.status_code == 200


@pytest.mark.django_db
def test_the_password_change_page_opens(admin_client: Client) -> None:
    user = UserFactory.create()

    # The route is named by the stock UserAdmin.get_urls and carries the auth app label
    # whichever model the admin serves.
    response = admin_client.get(reverse("admin:auth_user_password_change", args=[user.pk]))

    assert response.status_code == 200


@pytest.mark.django_db
def test_the_add_form_creates_a_user_with_a_normalised_email(admin_client: Client) -> None:
    response = admin_client.post(
        reverse("admin:users_user_add"),
        {
            "email": "New.Angler@Example.COM",
            "usable_password": "true",
            "password1": "sturgeon-lantern-73",
            "password2": "sturgeon-lantern-73",
        },
    )

    assert response.status_code == 302
    assert User.objects.filter(email="new.angler@example.com").exists()
