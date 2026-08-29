import pytest
from django.utils.translation import override

from catalog.selectors import search_products
from catalog.tests.factories import ProductFactory


@pytest.mark.django_db
def test_a_word_from_the_name_finds_the_product_in_every_language() -> None:
    product = ProductFactory.create(
        name_uk="Котушка Shimano Stradic",
        name_ru="Катушка Shimano Stradic",
        name_en="Shimano Stradic reel",
    )

    # The English term is the plural of what the name holds: the built-in configurations
    # stem, and a customer typing "reels" is looking for a reel.
    for language, term in (("uk", "котушка"), ("ru", "катушки"), ("en", "reels")):
        with override(language):
            assert list(search_products(term)) == [product]


@pytest.mark.django_db
def test_a_word_from_the_description_finds_the_product() -> None:
    """Section 3.1 of the assignment searches the description, not only the name."""
    product = ProductFactory.create(
        name_uk="Волосінь Sufix",
        description_uk="Плетена волосінь для фідерної ловлі на течії.",
    )

    with override("uk"):
        assert list(search_products("фідерної")) == [product]


@pytest.mark.django_db
def test_the_active_language_decides_which_column_is_searched() -> None:
    """A Russian-only product is invisible from the Ukrainian storefront."""
    product = ProductFactory.create(
        name_uk=None,
        name_ru="Катушка Shimano",
        description_uk=None,
        description_ru="Задний фрикцион и запасная шпуля.",
    )

    with override("ru"):
        assert list(search_products("фрикцион")) == [product]
    with override("uk"):
        assert list(search_products("фрикцион")) == []


@pytest.mark.django_db
def test_a_diacritic_in_the_stored_name_does_not_have_to_be_typed() -> None:
    """The classic Russian case: nobody reaches for the e-diaeresis key."""
    product = ProductFactory.create(name_uk=None, name_ru="Блёсна колеблющаяся Kastmaster")

    with override("ru"):
        assert list(search_products("блесна")) == [product]


@pytest.mark.django_db
def test_a_misspelled_name_falls_through_to_the_trigram_pass() -> None:
    product = ProductFactory.create(name_uk="Котушка Shimano Stradic FL")

    with override("uk"):
        misspelled = search_products("stradik")
        spelled = search_products("stradic")

    assert list(misspelled) == [product]
    assert list(spelled) == [product]
    # The two passes are told apart by the annotation each one carries: an exact term is
    # never diluted by rows that only look like it.
    assert "similarity" in misspelled.query.annotations
    assert "rank" in spelled.query.annotations


@pytest.mark.django_db
def test_an_inactive_product_is_never_returned() -> None:
    ProductFactory.create(name_uk="Котушка Shimano Stradic", is_active=False)

    with override("uk"):
        assert list(search_products("котушка")) == []
        assert list(search_products("stradik")) == []


@pytest.mark.django_db
def test_a_blank_term_returns_nothing_rather_than_the_whole_catalogue() -> None:
    ProductFactory.create_batch(3)

    with override("uk"):
        for term in ("", "   "):
            assert list(search_products(term)) == []


@pytest.mark.django_db
def test_the_word_in_a_name_outranks_the_same_word_in_a_description() -> None:
    named = ProductFactory.create(name_uk="Фідер Shimano Aero X7")
    described = ProductFactory.create(
        name_uk="Вудлище Daiwa Ninja",
        description_uk="Універсальне вудлище, підходить і під фідер.",
    )

    with override("uk"):
        assert list(search_products("фідер")) == [named, described]


@pytest.mark.django_db
def test_search_falls_back_to_ukrainian_when_no_language_is_active() -> None:
    """A management command or a Celery task runs with translations switched off."""
    product = ProductFactory.create(name_uk="Котушка Shimano Stradic")

    with override(None):
        assert list(search_products("котушка")) == [product]
