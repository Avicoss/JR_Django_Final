from factory.declarations import Sequence, SubFactory
from factory.django import DjangoModelFactory

from users.models import Address, User


class UserFactory(DjangoModelFactory[User]):
    class Meta:
        model = User

    email = Sequence(lambda n: f"angler{n}@example.com")
    first_name = "Taras"
    last_name = "Bondarenko"
    phone = "+380501234567"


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
