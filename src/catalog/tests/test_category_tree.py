"""The catalogue sidebar's two-level category tree: <details> and <summary>, no script.

Same mechanism and the same rule as the filter sections (task 2.4): the branch a
customer is standing in opens on load. list_catalog_category_tree reads every active
category in one query and groups it in Python by the path treebeard already stores,
rather than asking get_children() once per root -- see its docstring.
"""

from typing import Any

import pytest
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import DjangoAssertNumQueries

from catalog.models import Category
from catalog.selectors import list_catalog_category_tree
from catalog.tests.factories import CategoryFactory

pytestmark = pytest.mark.django_db


def _branch(name: str, **kwargs: Any) -> tuple[Category, Category]:
    root: Category = CategoryFactory.create(name=name, **kwargs)
    child: Category = CategoryFactory.create(name=f"{name} child", parent=root)
    return root, child


def test_the_tree_groups_each_child_under_its_own_root() -> None:
    reels, spinning_reels = _branch("Reels")
    rods, feeder_rods = _branch("Rods")

    tree = {root.category.name: root for root in list_catalog_category_tree(None)}

    assert [child.category.pk for child in tree["Reels"].children] == [spinning_reels.pk]
    assert [child.category.pk for child in tree["Rods"].children] == [feeder_rods.pk]


def test_a_root_with_no_children_offers_an_empty_list() -> None:
    CategoryFactory.create(name="Accessories")

    tree = list_catalog_category_tree(None)

    assert tree[0].children == []


def test_an_inactive_category_is_not_in_the_tree() -> None:
    CategoryFactory.create(name="Retired", is_active=False)

    assert list_catalog_category_tree(None) == []


def test_an_inactive_child_is_not_in_its_parents_children() -> None:
    reels, _spinning_reels = _branch("Reels")
    CategoryFactory.create(name="Withdrawn reels", parent=reels, is_active=False)

    tree = list_catalog_category_tree(None)

    assert len(tree[0].children) == 1


def test_nothing_opens_or_marks_current_when_no_category_is_selected() -> None:
    _branch("Reels")

    tree = list_catalog_category_tree(None)

    assert not any(root.is_current or root.is_open for root in tree)
    assert not any(child.is_current for root in tree for child in root.children)


def test_the_root_itself_is_marked_current_and_open() -> None:
    reels, _spinning_reels = _branch("Reels")

    tree = {root.category.pk: root for root in list_catalog_category_tree(reels)}

    assert tree[reels.pk].is_current
    assert tree[reels.pk].is_open


def test_a_selected_child_opens_its_parent_without_marking_the_parent_current() -> None:
    reels, spinning_reels = _branch("Reels")

    tree = {root.category.pk: root for root in list_catalog_category_tree(spinning_reels)}
    reels_node = tree[reels.pk]
    child_node = next(
        child for child in reels_node.children if child.category.pk == spinning_reels.pk
    )

    assert reels_node.is_open
    assert not reels_node.is_current
    assert child_node.is_current


def test_an_unrelated_branch_stays_closed() -> None:
    reels, _spinning_reels = _branch("Reels")
    _rods, feeder_rods = _branch("Rods")

    tree = {root.category.pk: root for root in list_catalog_category_tree(feeder_rods)}

    assert not tree[reels.pk].is_open


def test_the_tree_costs_one_query_regardless_of_its_size(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    for index in range(5):
        root = CategoryFactory.create(name=f"Root {index}")
        for child_index in range(3):
            CategoryFactory.create(name=f"Root {index} child {child_index}", parent=root)

    with django_assert_num_queries(1):
        list_catalog_category_tree(None)


def test_the_sidebar_shows_both_levels_of_the_tree(client: Client) -> None:
    _branch("Reels")

    body = client.get("/en/products/").content.decode()

    assert "Reels" in body
    assert "Reels child" in body


def _branch_open(body: str, root_name: str) -> bool:
    """Whether the <details> following the root's own <li> carries `open`.

    The root's link and its toggle are two separate elements now (task 2.4 follow-up:
    a link nested inside <summary> swallowed every click as navigation instead of a
    toggle), so this finds the <li> naming the root and reads the <details> inside it,
    rather than assuming the two are the same element.
    """
    tree_nav = body.split('aria-label="Catalogue categories"')[1]
    li_start = tree_nav.index(f">{root_name}</a>")
    li_segment = tree_nav[li_start : li_start + tree_nav[li_start:].index("</li>")]
    assert '<details class="category-tree__branch"' in li_segment, (
        f"no branch found for {root_name!r}"
    )
    attrs = li_segment.split('<details class="category-tree__branch"')[1].partition(">")[0]
    return "open" in attrs


def test_the_branch_holding_the_current_child_category_opens(client: Client) -> None:
    reels, spinning_reels = _branch("Reels")

    body = client.get(f"/en/category/{spinning_reels.slug}/").content.decode()

    assert _branch_open(body, "Reels")


def test_an_unrelated_branch_stays_closed_on_the_page(client: Client) -> None:
    _reels, _spinning_reels = _branch("Reels")
    _rods, feeder_rods = _branch("Rods")

    body = client.get(f"/en/category/{feeder_rods.slug}/").content.decode()

    assert not _branch_open(body, "Reels")
    assert _branch_open(body, "Rods")


def test_the_root_itself_still_links_to_its_own_listing(client: Client) -> None:
    """The toggle replaced nothing: a branch is a real category with products of its
    own, and the link to it has to survive alongside the new disclosure control."""
    reels, _spinning_reels = _branch("Reels")

    body = client.get("/en/products/").content.decode()

    assert f'href="{reverse("catalog:category", args=[reels.slug])}"' in body


def test_the_toggle_is_not_a_link(client: Client) -> None:
    """The defect a live run of the app caught: a link nested inside <summary> reads as
    one control and swallows every click as navigation instead of a toggle."""
    _branch("Reels")

    body = client.get("/en/products/").content.decode()

    summary = body.split("<summary")[1].split("</summary>")[0]
    assert "<a " not in summary
