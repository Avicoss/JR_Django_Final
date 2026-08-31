from decimal import Decimal

import pytest
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from catalog.models import Brand, Category, Product, ProductImage, ProductVariant
from catalog.tests.factories import (
    BrandFactory,
    CategoryFactory,
    ProductFactory,
    ProductImageFactory,
    ProductVariantFactory,
)
from core.money import Money


@pytest.mark.django_db
def test_two_products_cannot_share_a_slug() -> None:
    ProductFactory.create(slug="shimano-stradic-c3000")

    with pytest.raises(IntegrityError), transaction.atomic():
        ProductFactory.create(slug="shimano-stradic-c3000")


@pytest.mark.django_db
def test_two_variants_cannot_share_a_sku() -> None:
    ProductVariantFactory.create(sku="SHM-STR-C3000")

    with pytest.raises(IntegrityError), transaction.atomic():
        ProductVariantFactory.create(sku="SHM-STR-C3000")


@pytest.mark.django_db
def test_a_variant_cannot_be_priced_below_zero() -> None:
    with pytest.raises(IntegrityError) as failure, transaction.atomic():
        ProductVariantFactory.create(price=Decimal("-1.00"))

    assert "variant_price_not_negative" in str(failure.value)


@pytest.mark.django_db
def test_active_leaves_out_what_is_switched_off() -> None:
    visible = ProductFactory.create()
    ProductFactory.create(is_active=False)

    assert list(Product.objects.active()) == [visible]


@pytest.mark.django_db
def test_active_leaves_out_switched_off_brands_variants_and_categories() -> None:
    BrandFactory.create(is_active=False, name="Hidden brand")
    ProductVariantFactory.create(is_active=False, sku="HIDDEN-SKU")
    CategoryFactory.create(is_active=False, name="Hidden category")

    assert not Brand.objects.active().filter(name="Hidden brand").exists()
    assert not ProductVariant.objects.active().filter(sku="HIDDEN-SKU").exists()
    assert not Category.objects.active().filter(name="Hidden category").exists()


@pytest.mark.django_db
def test_active_categories_keep_the_tree_api() -> None:
    """active() is added to the treebeard manager, not put in place of it."""
    root = CategoryFactory.create()
    CategoryFactory.create(parent=root)

    assert Category.objects.active().count() == 2
    assert list(Category.objects.get_root_nodes()) == [root]


@pytest.mark.django_db
def test_the_variant_price_becomes_money_in_the_shop_currency() -> None:
    variant = ProductVariantFactory.create(price=Decimal("2450.00"))

    price = variant.price_money

    assert price == Money(Decimal("2450.00"), settings.SHOP_CURRENCY)
    assert price.currency == "UAH"
    assert isinstance(price.amount, Decimal)


@pytest.mark.django_db
def test_the_price_stays_a_decimal_after_a_round_trip() -> None:
    """A price read back as a float would already have lost the kopecks it has to keep."""
    variant = ProductVariantFactory.create(price=Decimal("1999.99"))

    stored = ProductVariant.objects.get(pk=variant.pk)

    assert isinstance(stored.price, Decimal)
    assert stored.price == Decimal("1999.99")


@pytest.mark.django_db
def test_variant_attributes_survive_the_round_trip_as_a_dict() -> None:
    variant = ProductVariantFactory.create(
        attributes={
            "spool_size": 3000,
            "line_diameter_mm": 0.25,
            "gear_ratio": "5.8:1",
            "sealed": True,
            "spare_spools": ["shallow", "deep"],
        }
    )

    stored = ProductVariant.objects.get(pk=variant.pk)

    assert stored.attributes == {
        "spool_size": 3000,
        "line_diameter_mm": 0.25,
        "gear_ratio": "5.8:1",
        "sealed": True,
        "spare_spools": ["shallow", "deep"],
    }
    assert isinstance(stored.attributes["spool_size"], int)
    assert isinstance(stored.attributes["line_diameter_mm"], float)


@pytest.mark.django_db
def test_a_variant_without_attributes_reads_back_as_an_empty_dict() -> None:
    variant = ProductVariantFactory.create(attributes={})

    assert ProductVariant.objects.get(pk=variant.pk).attributes == {}


@pytest.mark.django_db
def test_a_category_that_still_has_products_cannot_be_deleted() -> None:
    product = ProductFactory.create()

    with pytest.raises(ProtectedError), transaction.atomic():
        product.category.delete()


@pytest.mark.django_db
def test_the_first_image_of_a_product_is_the_one_with_the_lowest_sort_order() -> None:
    product = ProductFactory.create()
    ProductImageFactory.create(product=product, alt_text="Rod in its bag", sort_order=2)
    ProductImageFactory.create(product=product, alt_text="Rod assembled", sort_order=1)

    main_image = product.images.first()

    assert main_image == ProductImage.objects.get(alt_text="Rod assembled")
    assert str(main_image) == "Rod assembled"


@pytest.mark.django_db
def test_a_category_records_when_it_was_created_and_last_changed() -> None:
    """Section 4 of the assignment asks for both, and MP_Node carries neither on its own."""
    category = CategoryFactory.create(name="Reels")
    created_at = category.created_at
    first_updated_at = category.updated_at

    category.name = "Spinning reels"
    category.save(update_fields=["name", "updated_at"])
    category.refresh_from_db()

    assert category.created_at == created_at
    assert category.updated_at > first_updated_at


@pytest.mark.django_db
def test_variants_come_back_in_their_explicit_position_order() -> None:
    """Not by name: "110" sorts before "50" as text, which is not the shelf order.

    The names below are deliberately created out of position order, so a test that
    passed by accident -- ordering happened to fall back to name and name happened to
    look right -- would fail here instead of staying silent.
    """
    product = ProductFactory.create()
    ProductVariantFactory.create(product=product, name="110 mm", position=3)
    ProductVariantFactory.create(product=product, name="50 mm", position=0)
    ProductVariantFactory.create(product=product, name="90 mm", position=2)
    ProductVariantFactory.create(product=product, name="70 mm", position=1)

    assert [variant.name for variant in product.variants.all()] == [
        "50 mm",
        "70 mm",
        "90 mm",
        "110 mm",
    ]


@pytest.mark.django_db
def test_variants_sharing_a_position_still_come_back_in_a_stable_order() -> None:
    """position is the primary key of the order, not the whole of it.

    Nothing requires every variant of a product to be given a distinct position, so the
    order has to stay total when several share one -- the same reason ProductImage's
    ordering does not stop at sort_order alone.
    """
    product = ProductFactory.create()
    for name in ("Charcoal", "Amber", "Blue"):
        ProductVariantFactory.create(product=product, name=name, position=0)

    assert [variant.name for variant in product.variants.all()] == ["Amber", "Blue", "Charcoal"]
