import pytest
from django.utils.translation import override

from catalog.models import Brand, Category, Product, ProductImage, ProductVariant
from catalog.tests.factories import (
    CategoryFactory,
    ProductFactory,
    ProductImageFactory,
    ProductVariantFactory,
)


@pytest.mark.django_db
def test_a_product_name_comes_back_in_the_language_that_is_active() -> None:
    ProductFactory.create(
        slug="shimano-stradic-2500",
        name_uk="Котушка Shimano Stradic",
        name_ru="Катушка Shimano Stradic",
        name_en="Shimano Stradic reel",
    )

    names = {}
    for language in ("uk", "ru", "en"):
        with override(language):
            names[language] = Product.objects.get(slug="shimano-stradic-2500").name

    assert names == {
        "uk": "Котушка Shimano Stradic",
        "ru": "Катушка Shimano Stradic",
        "en": "Shimano Stradic reel",
    }


@pytest.mark.django_db
def test_switching_the_active_language_switches_what_one_object_reports() -> None:
    """The same instance, not a fresh query: the value follows the language, not the row."""
    product = ProductFactory.create(name_uk="Волосінь", name_ru="Леска", name_en="Line")

    with override("uk"):
        assert product.name == "Волосінь"
    with override("en"):
        assert product.name == "Line"
    with override("ru"):
        assert product.name == "Леска"


@pytest.mark.django_db
def test_a_translation_that_was_never_filled_falls_back_to_ukrainian() -> None:
    """An empty product name in the catalogue is worse than one in the wrong language."""
    product = ProductFactory.create(
        name_uk="Гачки Owner",
        name_ru=None,
        name_en="",
        description_uk="Гачки з довгим цівʼям.",
        description_ru=None,
        description_en="",
    )

    with override("ru"):
        assert product.name == "Гачки Owner"
        assert product.description == "Гачки з довгим цівʼям."
    with override("en"):
        assert product.name == "Гачки Owner"
        assert product.description == "Гачки з довгим цівʼям."


@pytest.mark.django_db
def test_the_category_name_and_the_variant_name_are_translated_too() -> None:
    category = CategoryFactory.create(name_uk="Котушки", name_ru="Катушки", name_en="Reels")
    variant = ProductVariantFactory.create(
        name_uk="лівостороння", name_ru="левосторонняя", name_en="left-hand retrieve"
    )

    with override("ru"):
        assert Category.objects.get(pk=category.pk).name == "Катушки"
        assert ProductVariant.objects.get(pk=variant.pk).name == "левосторонняя"


@pytest.mark.django_db
def test_the_image_alt_text_is_translated() -> None:
    """A screen reader reads this out, so it has to be in the language of the page."""
    image = ProductImageFactory.create(
        alt_text_uk="Котушка з передньою фрикційною гайкою",
        alt_text_ru="Катушка с передней фрикционной гайкой",
        alt_text_en="Reel with a front drag knob",
    )

    with override("en"):
        assert ProductImage.objects.get(pk=image.pk).alt_text == "Reel with a front drag knob"


@pytest.mark.django_db
def test_a_product_is_found_by_its_slug_from_every_language() -> None:
    """One slug per product (ADR 0005): the language lives in the path prefix only."""
    product = ProductFactory.create(slug="shimano-stradic-2500", name_uk="Котушка")

    for language in ("uk", "ru", "en"):
        with override(language):
            assert Product.objects.get(slug="shimano-stradic-2500").pk == product.pk


def test_the_slug_keeps_one_column_for_all_three_languages() -> None:
    for model in (Category, Product):
        columns = {field.name for field in model._meta.get_fields()}
        assert "slug" in columns
        assert not columns & {"slug_uk", "slug_ru", "slug_en"}


def test_the_brand_is_not_translated_at_all() -> None:
    """Shimano is Shimano in all three languages."""
    columns = {field.name for field in Brand._meta.get_fields()}

    assert not columns & {"name_uk", "name_ru", "name_en", "slug_uk", "slug_ru", "slug_en"}


@pytest.mark.django_db
def test_listing_products_gains_no_join_from_the_translations() -> None:
    """The reason for column-based translations over a side table (ADR 0005)."""
    with override("ru"):
        listing = str(Product.objects.active().order_by("name").query)

    assert "JOIN" not in listing.upper()
    assert '"catalog_product"."name_ru"' in listing


@pytest.mark.django_db
def test_repairing_the_tree_still_works_on_a_translated_model() -> None:
    """fix_tree writes depth as Length(path) / steplen, which modeltranslation chokes on."""
    root = CategoryFactory.create()
    CategoryFactory.create(parent=root)

    Category.objects.fix_tree()

    assert Category.objects.find_problems() == ([], [], [], [], [])
