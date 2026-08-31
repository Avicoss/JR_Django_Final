import pytest
from django.test import Client
from django.urls import reverse

from catalog.models import Category
from catalog.tests.factories import (
    BrandFactory,
    CategoryFactory,
    ProductFactory,
    ProductVariantFactory,
)


@pytest.mark.django_db
def test_the_category_tree_list_opens(admin_client: Client) -> None:
    CategoryFactory.create(parent=CategoryFactory.create())

    response = admin_client.get(reverse("admin:catalog_category_changelist"))

    assert response.status_code == 200


@pytest.mark.django_db
def test_the_category_change_page_opens(admin_client: Client) -> None:
    category = CategoryFactory.create()

    response = admin_client.get(reverse("admin:catalog_category_change", args=[category.pk]))

    assert response.status_code == 200


@pytest.mark.django_db
def test_the_category_add_form_puts_the_node_under_the_chosen_parent(
    admin_client: Client,
) -> None:
    parent = CategoryFactory.create(name="Reels", slug="reels")

    response = admin_client.post(
        reverse("admin:catalog_category_add"),
        {
            # The form has one input per language and none called "name": the admin of a
            # translated model edits the language columns, not the original field.
            "name_uk": "Spinning reels",
            "slug": "spinning-reels",
            "is_active": "on",
            "treebeard_ref_node": str(parent.pk),
            "treebeard_position": "first-child",
        },
    )

    assert response.status_code == 302
    child = Category.objects.get(slug="spinning-reels")
    assert Category.objects.get_parent(child) == parent


@pytest.mark.django_db
def test_dragging_a_node_onto_another_one_moves_it(admin_client: Client) -> None:
    """The change list is a tree because the admin can post a move; this is that post."""
    root = CategoryFactory.create(name="Rods", slug="rods")
    other = CategoryFactory.create(name="Reels", slug="reels")

    response = admin_client.post(
        reverse("admin:catalog_category_changelist") + "move/",
        {"node": str(other.pk), "target": str(root.pk), "relation": "child"},
    )

    assert response.status_code == 200
    assert Category.objects.get_parent(Category.objects.get(pk=other.pk)) == root


@pytest.mark.django_db
def test_the_brand_list_opens(admin_client: Client) -> None:
    BrandFactory.create()

    response = admin_client.get(reverse("admin:catalog_brand_changelist"))

    assert response.status_code == 200


@pytest.mark.django_db
def test_the_product_list_opens(admin_client: Client) -> None:
    ProductFactory.create()

    response = admin_client.get(reverse("admin:catalog_product_changelist"))

    assert response.status_code == 200


@pytest.mark.django_db
def test_the_product_change_page_opens_with_its_variants_and_images(
    admin_client: Client,
) -> None:
    variant = ProductVariantFactory.create()

    response = admin_client.get(reverse("admin:catalog_product_change", args=[variant.product_id]))

    assert response.status_code == 200
    assert variant.sku in response.content.decode()


@pytest.mark.django_db
def test_the_variant_list_opens(admin_client: Client) -> None:
    ProductVariantFactory.create()

    response = admin_client.get(reverse("admin:catalog_productvariant_changelist"))

    assert response.status_code == 200


@pytest.mark.django_db
def test_the_variant_change_page_opens(admin_client: Client) -> None:
    variant = ProductVariantFactory.create()

    response = admin_client.get(reverse("admin:catalog_productvariant_change", args=[variant.pk]))

    assert response.status_code == 200


@pytest.mark.django_db
def test_the_product_list_can_be_filtered_by_category(admin_client: Client) -> None:
    wanted_category = CategoryFactory.create(name="Reels", slug="reels")
    wanted = ProductFactory.create(category=wanted_category)
    ProductFactory.create(category=CategoryFactory.create(name="Rods", slug="rods"))

    response = admin_client.get(
        reverse("admin:catalog_product_changelist"), {"category__id__exact": wanted_category.pk}
    )

    assert [row.pk for row in response.context["cl"].result_list] == [wanted.pk]


@pytest.mark.django_db
def test_the_variant_list_can_be_filtered_by_product(admin_client: Client) -> None:
    wanted_product = ProductFactory.create()
    wanted_variant = ProductVariantFactory.create(product=wanted_product)
    ProductVariantFactory.create()

    response = admin_client.get(
        reverse("admin:catalog_productvariant_changelist"),
        {"product__id__exact": wanted_product.pk},
    )

    assert [row.pk for row in response.context["cl"].result_list] == [wanted_variant.pk]
