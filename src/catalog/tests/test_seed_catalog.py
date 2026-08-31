from io import StringIO

import pytest
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils.translation import override

from catalog.management.commands.seed_catalog import catalogue_lines, product_slug
from catalog.models import Brand, Category, Product, ProductImage, ProductVariant
from catalog.selectors import search_products
from inventory.models import StockItem
from inventory.tests.test_ledger import replay_from_zero

# Small on purpose: the command seeds two hundred products by default and each one
# writes its photos through storage. Twenty is the smallest run that still contains
# every state the assortment is supposed to carry, out-of-stock flavours included.
SEEDED = 20


def seed(**options: object) -> None:
    call_command("seed_catalog", stdout=StringIO(), **options)


def stored_name(image: ProductImage) -> str:
    """The key the photo was written under. Blank only if the field was never filled."""
    assert image.image.name is not None
    return image.image.name


@pytest.fixture
def seeded_catalogue() -> None:
    seed(count=SEEDED)


@pytest.mark.django_db
def test_every_seeded_product_has_a_category_a_variant_and_a_photo(
    seeded_catalogue: None,
) -> None:
    products = Product.objects.prefetch_related("variants", "images").select_related("category")

    assert products.count() == SEEDED
    for product in products:
        assert product.category_id is not None
        assert product.variants.exists()
        assert product.images.exists()


@pytest.mark.django_db
def test_a_second_run_adds_nothing(seeded_catalogue: None) -> None:
    before = {
        model: model.objects.count()
        for model in (Category, Brand, Product, ProductVariant, ProductImage, StockItem)
    }

    seed(count=SEEDED)

    assert {model: model.objects.count() for model in before} == before


@pytest.mark.django_db
def test_purge_removes_what_was_seeded(seeded_catalogue: None) -> None:
    stored = [stored_name(image) for image in ProductImage.objects.all()]
    assert stored

    seed(purge=True)

    assert Product.objects.count() == 0
    assert ProductVariant.objects.count() == 0
    assert ProductImage.objects.count() == 0
    assert Category.objects.count() == 0
    assert Brand.objects.count() == 0
    assert [name for name in stored if default_storage.exists(name)] == []


@pytest.mark.django_db
def test_purge_leaves_a_category_that_still_holds_someone_elses_product(
    seeded_catalogue: None,
) -> None:
    """The flag erases the seed, not the catalogue: PROTECT would refuse anyway."""
    kept = Product.objects.first()
    assert kept is not None
    category = kept.category
    kept.slug = "hand-made-product"
    kept.save(update_fields=["slug"])

    seed(purge=True)

    assert Product.objects.filter(slug="hand-made-product").exists()
    assert Category.objects.filter(pk=category.pk).exists()


@pytest.mark.django_db
def test_every_stock_level_equals_a_replay_of_its_movements(seeded_catalogue: None) -> None:
    """The seed went through the ledger. A counter it wrote directly would fail here."""
    assert StockItem.objects.exists()
    for stock_item in StockItem.objects.prefetch_related("movements"):
        assert stock_item.movements.exists()
        assert (
            stock_item.quantity_on_hand,
            stock_item.quantity_reserved,
        ) == replay_from_zero(stock_item)


@pytest.mark.django_db
def test_both_ways_of_being_out_of_stock_are_present(seeded_catalogue: None) -> None:
    """The storefront has to render an empty shelf, so the data holds both of its shapes."""
    on_the_shelf = StockItem.objects.filter(quantity_on_hand__gt=0).count()
    assert 0 < on_the_shelf < ProductVariant.objects.count()

    assert ProductVariant.objects.filter(stock__isnull=True).exists()
    assert StockItem.objects.filter(quantity_on_hand=0).exists()


@pytest.mark.django_db
def test_a_count_the_assortment_cannot_fill_is_refused() -> None:
    """Silently seeding fewer products than asked for would be the worse answer."""
    with pytest.raises(CommandError):
        seed(count=len(catalogue_lines()) + 1)

    assert Product.objects.count() == 0


@pytest.mark.django_db
def test_a_seeded_product_is_found_by_search_in_every_language(seeded_catalogue: None) -> None:
    product = Product.objects.exclude(name_ru=None).exclude(name_en=None).order_by("id").first()
    assert product is not None

    for language in ("uk", "ru", "en"):
        term = str(getattr(product, f"name_{language}")).split()[0]
        with override(language):
            assert product in list(search_products(term).products)


@pytest.mark.django_db
def test_part_of_the_catalogue_is_left_for_the_ukrainian_fallback_to_carry(
    seeded_catalogue: None,
) -> None:
    untranslated = Product.objects.filter(name_ru=None)
    assert untranslated.exists()

    with override("uk"):
        ukrainian = {product.pk: product.name for product in untranslated}
    with override("ru"):
        for product in untranslated:
            assert product.name == ukrainian[product.pk]


@pytest.mark.django_db
def test_a_seeded_photo_can_be_read_back_from_storage(seeded_catalogue: None) -> None:
    image = ProductImage.objects.order_by("id").first()
    assert image is not None

    assert default_storage.exists(stored_name(image))
    with image.image.open("rb") as stored:
        assert stored.read(8) == b"\x89PNG\r\n\x1a\n"


@pytest.mark.django_db
def test_seeded_variants_of_a_multi_variant_product_ascend_by_size() -> None:
    """position is proof, not assertion: the shelf order the command writes is read back.

    Yo-Zuri 3DB Minnow is seeded with four crankbait lengths, authored ascending in
    seed_catalog.LEAVES["crankbaits"]. count is computed from catalogue_lines() rather
    than hardcoded, so the test does not depend on the shuffle's fixed seed matching a
    number written down here.
    """
    lines = catalogue_lines()
    index = lines.index(("crankbaits", "Yo-Zuri", "3DB Minnow"))
    seed(count=index + 1)

    product = Product.objects.get(slug=product_slug("Yo-Zuri", "3DB Minnow"))
    variants = list(product.variants.all())
    lengths = [variant.attributes["length_mm"] for variant in variants]

    assert len(lengths) > 1
    assert lengths == sorted(lengths)
    assert [variant.position for variant in variants] == list(range(len(variants)))
