"""users:address-* -- the customer's own address book: CRUD, ownership, and the default.

Ownership is the same rule as the cart in 3.1 and order history in 4.1: every address a
view touches is read scoped to the signed-in customer, never by an id alone, so a
neighbour's address can be neither opened, changed nor deleted -- not merely hidden.

The default is guarded by a partial unique index (users.models.Address.Meta,
one_default_address_per_user); users.services.set_default_address swaps it inside one
locked transaction, and test_choosing_a_default_races_leave_exactly_one_winner below
proves that holds under real concurrency, not merely under a single thread.
"""

import threading

import pytest
from django.db import connection
from django.test import Client
from pytest_django.fixtures import DjangoAssertNumQueries

from orders.tests.factories import OrderFactory
from users.models import Address
from users.services import set_default_address
from users.tests.factories import AddressFactory, UserFactory

pytestmark = pytest.mark.django_db

BOOK_URL = "/en/account/addresses/"
ADD_URL = "/en/account/addresses/add/"
LOGIN_URL = "/en/account/login/"


def _edit_url(address: Address) -> str:
    return f"/en/account/addresses/{address.pk}/edit/"


def _delete_url(address: Address) -> str:
    return f"/en/account/addresses/{address.pk}/delete/"


def _default_url(address: Address) -> str:
    return f"/en/account/addresses/{address.pk}/default/"


_NEW_ADDRESS = {
    "recipient_name": "Taras Bondarenko",
    "recipient_phone": "+380501234567",
    "region": "Kyivska",
    "city": "Kyiv",
    "street": "Khreshchatyk",
    "building": "22",
    "apartment": "7",
    "postal_code": "01001",
}


def test_a_signed_in_customer_can_add_an_address(client: Client) -> None:
    customer = UserFactory.create()
    client.force_login(customer)

    response = client.post(ADD_URL, _NEW_ADDRESS)

    assert response.status_code == 302
    address = Address.objects.get(user=customer)
    assert address.city == "Kyiv"
    # The customer's first address is the one checkout will find, without a second
    # click to promote it -- nobody would expect their only address not to be it.
    assert address.is_default is True


def test_the_add_address_page_renders_an_empty_form(client: Client) -> None:
    customer = UserFactory.create()
    client.force_login(customer)

    response = client.get(ADD_URL)

    assert response.status_code == 200
    assert "Save address" in response.content.decode()


def test_a_second_address_is_not_the_default(client: Client) -> None:
    customer = UserFactory.create()
    first = AddressFactory.create(user=customer, is_default=True, city="Lviv")
    client.force_login(customer)

    client.post(ADD_URL, _NEW_ADDRESS)

    new_address = Address.objects.get(user=customer, city="Kyiv")
    first.refresh_from_db()
    assert new_address.is_default is False
    assert first.is_default is True
    assert Address.objects.filter(user=customer, is_default=True).count() == 1


def test_a_customer_can_edit_their_own_address(client: Client) -> None:
    customer = UserFactory.create()
    address = AddressFactory.create(user=customer, city="Kyiv")
    client.force_login(customer)

    response = client.post(_edit_url(address), _NEW_ADDRESS | {"city": "Lviv"})

    assert response.status_code == 302
    address.refresh_from_db()
    assert address.city == "Lviv"


def test_the_edit_form_arrives_filled_in_with_the_stored_address(client: Client) -> None:
    customer = UserFactory.create()
    address = AddressFactory.create(user=customer, city="Lviv", street="Svobody")
    client.force_login(customer)

    page = client.get(_edit_url(address)).content.decode()

    assert 'value="Lviv"' in page
    assert 'value="Svobody"' in page


def test_a_customer_can_delete_their_own_address(client: Client) -> None:
    customer = UserFactory.create()
    address = AddressFactory.create(user=customer)
    client.force_login(customer)

    response = client.post(_delete_url(address))

    assert response.status_code == 302
    assert not Address.objects.filter(pk=address.pk).exists()


def test_a_customer_can_make_another_address_the_default(client: Client) -> None:
    customer = UserFactory.create()
    first = AddressFactory.create(user=customer, is_default=True)
    second = AddressFactory.create(user=customer)
    client.force_login(customer)

    response = client.post(_default_url(second))

    assert response.status_code == 302
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.is_default is False
    assert second.is_default is True


def test_a_customer_cannot_open_somebody_elses_address_to_edit(client: Client) -> None:
    owner = UserFactory.create()
    address = AddressFactory.create(user=owner, city="Owner's city")
    intruder = UserFactory.create()
    client.force_login(intruder)

    response = client.get(_edit_url(address))

    assert response.status_code == 404


def test_a_customer_cannot_change_somebody_elses_address(client: Client) -> None:
    owner = UserFactory.create()
    address = AddressFactory.create(user=owner, city="Owner's city")
    intruder = UserFactory.create()
    client.force_login(intruder)

    response = client.post(_edit_url(address), _NEW_ADDRESS | {"city": "Hijacked"})

    assert response.status_code == 404
    address.refresh_from_db()
    assert address.city == "Owner's city"


def test_a_customer_cannot_delete_somebody_elses_address(client: Client) -> None:
    owner = UserFactory.create()
    address = AddressFactory.create(user=owner)
    intruder = UserFactory.create()
    client.force_login(intruder)

    response = client.post(_delete_url(address))

    assert response.status_code == 404
    assert Address.objects.filter(pk=address.pk).exists()


def test_a_customer_cannot_make_somebody_elses_address_the_default(client: Client) -> None:
    owner = UserFactory.create()
    address = AddressFactory.create(user=owner)
    intruder = UserFactory.create()
    client.force_login(intruder)

    response = client.post(_default_url(address))

    assert response.status_code == 404
    address.refresh_from_db()
    assert address.is_default is False


def test_address_delete_through_get_is_refused(client: Client) -> None:
    customer = UserFactory.create()
    address = AddressFactory.create(user=customer)
    client.force_login(customer)

    response = client.get(_delete_url(address))

    assert response.status_code == 405
    assert Address.objects.filter(pk=address.pk).exists()


def test_address_set_default_through_get_is_refused(client: Client) -> None:
    customer = UserFactory.create()
    address = AddressFactory.create(user=customer)
    client.force_login(customer)

    response = client.get(_default_url(address))

    assert response.status_code == 405


def test_deleting_an_address_leaves_a_placed_order_reading_exactly_as_it_did(
    client: Client,
) -> None:
    """An order copies its address at checkout (task 1.5); the address book afterwards
    is not where the order page reads it from.
    """
    customer = UserFactory.create()
    address = AddressFactory.create(user=customer, is_default=True, city="Lviv", street="Svobody")
    order = OrderFactory.create(
        customer=customer,
        recipient_name=address.recipient_name,
        recipient_phone=address.recipient_phone,
        region=address.region,
        city=address.city,
        street=address.street,
        building=address.building,
        apartment=address.apartment,
        postal_code=address.postal_code,
    )

    address.delete()

    order.refresh_from_db()
    assert order.city == "Lviv"
    assert order.street == "Svobody"
    client.force_login(customer)
    page = client.get(f"/en/orders/{order.number}/").content.decode()
    assert "Lviv" in page
    assert "Svobody" in page


def test_deleting_the_default_address_leaves_the_checkout_working(client: Client) -> None:
    """Nothing promotes a replacement default automatically (see .workspace/STATE.md):
    the checkout still has to open and prefill from whatever Address.Meta.ordering
    finds first once there is no default any more.
    """
    customer = UserFactory.create()
    only_address = AddressFactory.create(user=customer, is_default=True, city="Lviv")
    client.force_login(customer)

    client.post(_delete_url(only_address))

    assert not Address.objects.filter(user=customer).exists()
    assert client.get(BOOK_URL).status_code == 200
    assert client.get("/en/checkout/").status_code == 200


def test_deleting_the_default_address_with_another_left_prefills_checkout_from_it(
    client: Client,
) -> None:
    customer = UserFactory.create()
    default = AddressFactory.create(user=customer, is_default=True, city="Kyiv")
    other = AddressFactory.create(user=customer, city="Lviv")
    client.force_login(customer)

    client.post(_delete_url(default))

    other.refresh_from_db()
    assert other.is_default is False
    assert Address.objects.filter(user=customer, is_default=True).count() == 0
    assert client.get(BOOK_URL).status_code == 200


def test_the_address_book_keeps_its_query_count_flat_as_addresses_grow(
    client: Client, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    customer = UserFactory.create()
    client.force_login(customer)
    AddressFactory.create_batch(3, user=customer)
    with django_assert_num_queries(5):
        client.get(BOOK_URL)

    AddressFactory.create_batch(20, user=customer)
    with django_assert_num_queries(5):
        client.get(BOOK_URL)


def test_an_anonymous_visitor_is_sent_to_the_login_page(client: Client) -> None:
    response = client.get(BOOK_URL)

    assert response.status_code == 302
    assert response.headers["Location"] == f"{LOGIN_URL}?next={BOOK_URL}"


@pytest.mark.parametrize("language", ["uk", "ru", "en"])
def test_the_address_book_answers_under_every_language_prefix(
    client: Client, language: str
) -> None:
    customer = UserFactory.create()
    client.force_login(customer)

    response = client.get(f"/{language}/account/addresses/")

    assert response.status_code == 200
    assert response.headers["Content-Language"] == language


@pytest.mark.django_db(transaction=True)
def test_choosing_a_default_races_leave_exactly_one_winner() -> None:
    """The pitfall users.services.set_default_address exists to close.

    Two requests each make a different address the default, at once. Unsetting every
    other default and setting this one is locked on the customer's own row (the same
    trick cart.services.lock_cart plays on a cart), so the two swaps queue instead of
    interleaving: neither the database's own one_default_address_per_user constraint is
    ever violated, nor does the account end the race with no default address at all.
    """
    customer = UserFactory.create()
    first = AddressFactory.create(user=customer, is_default=True)
    second = AddressFactory.create(user=customer)
    both_ready = threading.Barrier(2)
    outcomes: dict[str, BaseException | None] = {}

    def choose(name: str, address: Address) -> None:
        failure: BaseException | None = None
        try:
            both_ready.wait(timeout=10)
            set_default_address(customer, address)
        # Broad on purpose and only here: the thread hands whatever went wrong back to
        # the assertions below, which are where a human sees it.
        except Exception as raised:
            failure = raised
        finally:
            connection.close()
        outcomes[name] = failure

    threads = [
        threading.Thread(target=choose, args=("first", first)),
        threading.Thread(target=choose, args=("second", second)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not any(thread.is_alive() for thread in threads), "a default swap never finished"
    assert outcomes["first"] is None, outcomes["first"]
    assert outcomes["second"] is None, outcomes["second"]
    assert Address.objects.filter(user=customer, is_default=True).count() == 1
