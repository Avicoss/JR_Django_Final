import pytest
from django.utils.translation import override

from catalog.selectors import list_search_results, search_products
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
            assert list(search_products(term).products) == [product]


@pytest.mark.django_db
def test_a_word_from_the_description_finds_the_product() -> None:
    """Section 3.1 of the assignment searches the description, not only the name."""
    product = ProductFactory.create(
        name_uk="Волосінь Sufix",
        description_uk="Плетена волосінь для фідерної ловлі на течії.",
    )

    with override("uk"):
        assert list(search_products("фідерної").products) == [product]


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
        assert list(search_products("фрикцион").products) == [product]
    with override("uk"):
        assert list(search_products("фрикцион").products) == []


@pytest.mark.django_db
def test_a_diacritic_in_the_stored_name_does_not_have_to_be_typed() -> None:
    """The classic Russian case: nobody reaches for the e-diaeresis key."""
    product = ProductFactory.create(name_uk=None, name_ru="Блёсна колеблющаяся Kastmaster")

    with override("ru"):
        assert list(search_products("блесна").products) == [product]


@pytest.mark.django_db
def test_an_exact_match_does_not_take_the_fallback_pass() -> None:
    product = ProductFactory.create(name_uk="Котушка Shimano Stradic FL")

    with override("uk"):
        result = search_products("stradic")

    assert list(result.products) == [product]
    assert result.is_fallback is False
    # The two passes are told apart by the annotation each one carries: an exact term is
    # never diluted by rows that only look like it.
    assert "rank" in result.products.query.annotations


@pytest.mark.django_db
def test_a_misspelled_name_falls_through_to_the_trigram_pass() -> None:
    product = ProductFactory.create(name_uk="Котушка Shimano Stradic FL")

    with override("uk"):
        result = search_products("stradik")

    assert list(result.products) == [product]
    # is_fallback is what lets a view tell a customer "this looks similar" apart from
    # "this is what you searched for" -- without it the two passes render identically
    # and a typo reads as a confident, wrong match.
    assert result.is_fallback is True
    assert "similarity" in result.products.query.annotations


@pytest.mark.django_db
def test_an_inactive_product_is_never_returned() -> None:
    ProductFactory.create(name_uk="Котушка Shimano Stradic", is_active=False)

    with override("uk"):
        assert list(search_products("котушка").products) == []
        assert list(search_products("stradik").products) == []


@pytest.mark.django_db
def test_a_blank_term_returns_nothing_rather_than_the_whole_catalogue() -> None:
    ProductFactory.create_batch(3)

    with override("uk"):
        for term in ("", "   "):
            result = search_products(term)
            assert list(result.products) == []
            assert result.is_fallback is False


@pytest.mark.django_db
def test_the_word_in_a_name_outranks_the_same_word_in_a_description() -> None:
    named = ProductFactory.create(name_uk="Фідер Shimano Aero X7")
    described = ProductFactory.create(
        name_uk="Вудлище Daiwa Ninja",
        description_uk="Універсальне вудлище, підходить і під фідер.",
    )

    with override("uk"):
        assert list(search_products("фідер").products) == [named, described]


@pytest.mark.django_db
def test_search_falls_back_to_ukrainian_when_no_language_is_active() -> None:
    """A management command or a Celery task runs with translations switched off."""
    product = ProductFactory.create(name_uk="Котушка Shimano Stradic")

    with override(None):
        assert list(search_products("котушка").products) == [product]


@pytest.mark.django_db
def test_search_results_carry_the_same_annotations_as_the_catalogue_listing() -> None:
    """list_search_results is what the search page filters and sorts through.

    Without min_price and has_stock on the queryset, catalog.filters.SearchProductFilter
    would fail the moment a customer touched the price range or the in-stock tick.
    ordered_quantity is deliberately not asserted here any more (task 7.2): it is no
    longer part of these annotations, only of sort_catalog_products's own "popular"
    branch, because nothing else -- not a template, not a filter -- ever read it.
    """
    ProductFactory.create(name_uk="Котушка Shimano Stradic")

    with override("uk"):
        result = list_search_results("котушка")
        product = result.products.get()

    # Annotated onto the queryset in catalog.selectors._with_catalog_annotations, not
    # fields mypy can see on the model itself.
    assert product.min_price is None or product.min_price >= 0  # type: ignore[attr-defined]
    assert product.has_stock in (True, False)  # type: ignore[attr-defined]
    assert result.is_fallback is False
