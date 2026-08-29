import pytest
from django.db import IntegrityError, transaction

from cart.models import Cart, CartItem, generate_cart_token
from cart.tests.factories import AnonymousCartFactory, CustomerCartFactory
from catalog.tests.factories import ProductVariantFactory
from users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def test_a_cart_owned_by_nobody_is_refused() -> None:
    with pytest.raises(IntegrityError, match="cart_has_exactly_one_owner"):
        Cart.objects.create()


def test_a_cart_owned_by_an_account_and_a_token_at_once_is_refused() -> None:
    user = UserFactory.create()

    with pytest.raises(IntegrityError, match="cart_has_exactly_one_owner"):
        Cart.objects.create(customer=user, token=generate_cart_token())


def test_an_account_cannot_hold_two_carts() -> None:
    user = UserFactory.create()
    Cart.objects.create(customer=user)

    with pytest.raises(IntegrityError, match="one_cart_per_customer"):
        Cart.objects.create(customer=user)


def test_two_anonymous_carts_are_allowed_and_never_share_a_token() -> None:
    first = AnonymousCartFactory.create()
    second = AnonymousCartFactory.create()

    assert first.token != second.token
    with pytest.raises(IntegrityError, match="cart_cart_token_key"):
        Cart.objects.create(token=first.token)


def test_a_token_is_long_enough_to_be_unguessable() -> None:
    # 32 bytes of CSPRNG output, urlsafe-encoded. The number is asserted because the
    # token is the whole of an anonymous customer's claim on their cart: shortening it
    # is a security change, and it should not be possible to make one quietly.
    token = generate_cart_token()

    assert len(token) == 43
    assert token != generate_cart_token()


def test_one_variant_cannot_take_two_lines_in_the_same_cart() -> None:
    cart = AnonymousCartFactory.create()
    variant = ProductVariantFactory.create()
    CartItem.objects.create(cart=cart, variant=variant, quantity=1)

    with pytest.raises(IntegrityError, match="one_cart_line_per_variant"):
        CartItem.objects.create(cart=cart, variant=variant, quantity=1)


def test_the_same_variant_may_sit_in_two_different_carts() -> None:
    variant = ProductVariantFactory.create()
    CartItem.objects.create(cart=AnonymousCartFactory.create(), variant=variant, quantity=1)
    CartItem.objects.create(cart=CustomerCartFactory.create(), variant=variant, quantity=1)

    assert CartItem.objects.count() == 2


@pytest.mark.parametrize("quantity", [0, -3])
def test_a_line_of_nothing_or_less_is_refused(quantity: int) -> None:
    cart = AnonymousCartFactory.create()

    with pytest.raises(IntegrityError, match="cart_item_quantity_positive"):
        CartItem.objects.create(
            cart=cart, variant=ProductVariantFactory.create(), quantity=quantity
        )


def test_deleting_a_variant_takes_its_cart_lines_with_it() -> None:
    variant = ProductVariantFactory.create()
    CartItem.objects.create(cart=AnonymousCartFactory.create(), variant=variant, quantity=2)

    variant.delete()

    assert not CartItem.objects.exists()
    # The cart itself survives; only the line it can no longer offer is gone.
    assert Cart.objects.count() == 1


def test_deleting_a_cart_takes_its_lines_with_it() -> None:
    cart = AnonymousCartFactory.create()
    CartItem.objects.create(cart=cart, variant=ProductVariantFactory.create(), quantity=2)

    with transaction.atomic():
        cart.delete()

    assert not CartItem.objects.exists()


def test_a_cart_names_its_owner_when_it_has_one() -> None:
    user = UserFactory.create(email="angler@example.com")
    account_cart = Cart.objects.create(customer=user)
    anonymous_cart = AnonymousCartFactory.create()

    # The token is deliberately absent from both: a cart is identified in a log or an
    # admin list without its bearer credential being written down beside it.
    token = anonymous_cart.token
    assert token
    assert str(account_cart) == "cart of angler@example.com"
    assert str(anonymous_cart) == f"anonymous cart {anonymous_cart.pk}"
    assert token not in str(anonymous_cart)


def test_a_line_reads_as_the_variant_and_how_many() -> None:
    variant = ProductVariantFactory.create(sku="SKU-00042")
    line = CartItem.objects.create(cart=AnonymousCartFactory.create(), variant=variant, quantity=3)

    assert str(line) == "SKU-00042 x 3"
