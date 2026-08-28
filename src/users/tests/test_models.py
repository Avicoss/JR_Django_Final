import pytest
from django.db import IntegrityError, transaction

from core.exceptions import InvariantViolation
from users.models import Address, User
from users.tests.factories import AddressFactory, UserFactory

PASSWORD = "sturgeon-lantern-73"


@pytest.mark.django_db
def test_create_user_stores_the_email_in_lower_case() -> None:
    user = User.objects.create_user("  Angler@Example.COM ", PASSWORD)

    assert user.email == "angler@example.com"
    assert user.check_password(PASSWORD)


@pytest.mark.django_db
def test_the_same_email_in_another_case_is_refused() -> None:
    User.objects.create_user("angler@example.com", PASSWORD)

    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.create_user("ANGLER@Example.com", PASSWORD)


@pytest.mark.django_db
def test_a_case_variant_that_went_around_save_is_refused_by_the_database() -> None:
    """bulk_create skips save(), which is the whole reason the functional index exists."""
    User.objects.create_user("angler@example.com", PASSWORD)

    with pytest.raises(IntegrityError) as failure, transaction.atomic():
        User.objects.bulk_create([User(email="ANGLER@Example.com")])

    assert "user_email_ci_unique" in str(failure.value)


def test_a_user_cannot_be_created_without_an_email() -> None:
    with pytest.raises(InvariantViolation):
        User.objects.create_user("", PASSWORD)


@pytest.mark.django_db
def test_create_superuser_grants_staff_and_superuser() -> None:
    owner = User.objects.create_superuser("owner@example.com", PASSWORD)

    assert owner.is_staff
    assert owner.is_superuser
    assert owner.is_active


def test_create_superuser_refuses_to_drop_either_flag() -> None:
    with pytest.raises(InvariantViolation):
        User.objects.create_superuser("owner@example.com", PASSWORD, is_staff=False)


@pytest.mark.django_db
def test_a_user_cannot_have_two_default_addresses() -> None:
    user = UserFactory.create()
    AddressFactory.create(user=user, is_default=True)

    with pytest.raises(IntegrityError) as failure, transaction.atomic():
        AddressFactory.create(user=user, is_default=True)

    assert "one_default_address_per_user" in str(failure.value)


@pytest.mark.django_db
def test_every_user_has_a_default_address_of_their_own() -> None:
    AddressFactory.create(user=UserFactory.create(), is_default=True)
    AddressFactory.create(user=UserFactory.create(), is_default=True)

    assert Address.objects.filter(is_default=True).count() == 2


@pytest.mark.django_db
def test_a_user_can_keep_several_addresses_that_are_not_the_default_one() -> None:
    user = UserFactory.create()
    AddressFactory.create_batch(3, user=user)

    assert user.addresses.count() == 3
