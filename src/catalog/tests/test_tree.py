import pytest
from pytest_django.fixtures import DjangoAssertNumQueries

from catalog.models import Category
from catalog.tests.factories import CategoryFactory


@pytest.fixture
def rods() -> Category:
    """Rods > Feeder rods > Quiver tips, with Spinning rods as a second branch."""
    root = CategoryFactory.create(name="Rods", slug="rods")
    feeder = CategoryFactory.create(parent=root, name="Feeder rods", slug="feeder-rods")
    CategoryFactory.create(parent=feeder, name="Quiver tips", slug="quiver-tips")
    CategoryFactory.create(parent=root, name="Spinning rods", slug="spinning-rods")
    return root


@pytest.mark.django_db
def test_a_node_lists_its_whole_subtree_in_depth_first_order(rods: Category) -> None:
    names = [category.name for category in Category.objects.get_descendants(rods)]

    assert names == ["Feeder rods", "Quiver tips", "Spinning rods"]


@pytest.mark.django_db
def test_a_node_lists_its_ancestors_from_the_root_down(rods: Category) -> None:
    tips = Category.objects.get(slug="quiver-tips")

    names = [category.name for category in Category.objects.get_ancestors(tips)]

    assert names == ["Rods", "Feeder rods"]
    assert tips.depth == 3


@pytest.mark.django_db
def test_a_subtree_of_three_levels_costs_one_query(
    rods: Category, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    """The reason for a materialized path: depth does not add round trips."""
    with django_assert_num_queries(1):
        assert len(list(Category.objects.get_descendants(rods))) == 3

    with django_assert_num_queries(1):
        assert len(list(Category.objects.get_tree(rods))) == 4

    tips = Category.objects.get(slug="quiver-tips")
    with django_assert_num_queries(1):
        assert len(list(Category.objects.get_ancestors(tips))) == 2


@pytest.mark.django_db
def test_moving_a_branch_carries_its_children_and_leaves_the_tree_consistent(
    rods: Category,
) -> None:
    feeder = Category.objects.get(slug="feeder-rods")
    spinning = Category.objects.get(slug="spinning-rods")

    Category.objects.move(feeder, spinning, "last-child")

    tips = Category.objects.get(slug="quiver-tips")
    assert [category.name for category in Category.objects.get_ancestors(tips)] == [
        "Rods",
        "Spinning rods",
        "Feeder rods",
    ]
    assert tips.depth == 4
    assert Category.objects.get(pk=spinning.pk).numchild == 1
    # find_problems returns five lists: unknown characters, wrong path length, orphans,
    # wrong depth, wrong numchild. All five have to stay empty after a move.
    assert Category.objects.find_problems() == ([], [], [], [], [])


@pytest.mark.django_db
def test_deleting_a_branch_takes_its_descendants_with_it(rods: Category) -> None:
    Category.objects.get(slug="feeder-rods").delete()

    assert not Category.objects.filter(slug="quiver-tips").exists()
    assert Category.objects.find_problems() == ([], [], [], [], [])
