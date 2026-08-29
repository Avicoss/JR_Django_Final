from factory.declarations import LazyFunction, SubFactory
from factory.django import DjangoModelFactory

from cart.models import Cart, CartItem, generate_cart_token
from catalog.tests.factories import ProductVariantFactory
from users.tests.factories import UserFactory


class AnonymousCartFactory(DjangoModelFactory[Cart]):
    class Meta:
        model = Cart

    token = LazyFunction(generate_cart_token)


class CustomerCartFactory(DjangoModelFactory[Cart]):
    class Meta:
        model = Cart

    customer = SubFactory(UserFactory)


class CartItemFactory(DjangoModelFactory[CartItem]):
    class Meta:
        model = CartItem

    cart = SubFactory(AnonymousCartFactory)
    variant = SubFactory(ProductVariantFactory)
    quantity = 1
