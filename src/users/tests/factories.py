from typing import Any

from factory.declarations import PostGeneration, Sequence, SubFactory
from factory.django import DjangoModelFactory

from users.models import Address, User

DEFAULT_PASSWORD = "sturgeon-lantern-73"


def _hash_password(user: User, create: bool, extracted: str | None, **kwargs: Any) -> None:
    # A plain function rather than a @factory.post_generation method: that decorator
    # binds "self" to the generated User at call time, not to the factory, which mypy
    # has no way to know -- a User is what a function written to take one can be
    # checked against.
    user.set_password(extracted or DEFAULT_PASSWORD)
    if create:
        user.save(update_fields=["password"])


class UserFactory(DjangoModelFactory[User]):
    class Meta:
        model = User
        skip_postgeneration_save = True

    email = Sequence(lambda n: f"angler{n}@example.com")
    first_name = "Taras"
    last_name = "Bondarenko"
    phone = "+380501234567"
    # Hashed rather than left unusable, so a factory user can log in through the real
    # form -- task 4.0 is the first place that needs to.
    password = PostGeneration(_hash_password)


class AddressFactory(DjangoModelFactory[Address]):
    class Meta:
        model = Address

    user = SubFactory(UserFactory)
    recipient_name = "Taras Bondarenko"
    recipient_phone = "+380501234567"
    region = "Kyivska"
    city = "Kyiv"
    street = "Khreshchatyk"
    building = "22"
    apartment = "7"
    postal_code = "01001"
