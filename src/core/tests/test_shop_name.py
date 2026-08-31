"""The shop is named in one place, and every page reads it from there.

Before this the name sat as a literal in three templates while two dozen others put
the description "Fishing tackle shop" in the browser tab instead. The first test below
is the one that keeps that from happening again: a second spelling in a new template
would render fine, look finished, and be found by a customer rather than by a check.
"""

from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse

_TEMPLATE_ROOT = Path(settings.BASE_DIR) / "src" / "templates"


def test_no_template_spells_the_name_itself() -> None:
    hardcoded = [
        str(template.relative_to(_TEMPLATE_ROOT))
        for template in sorted(_TEMPLATE_ROOT.rglob("*.html"))
        if settings.SHOP_NAME in template.read_text(encoding="utf-8")
    ]

    assert not hardcoded, (
        f"these templates write {settings.SHOP_NAME} out instead of rendering "
        f"shop_name, so a rename would leave the old name behind in them: {hardcoded}"
    )


def test_the_name_is_never_a_message_to_translate() -> None:
    """A brand name has no Ukrainian and no Russian, so it must not reach a catalogue."""
    carrying = [
        catalogue.parts[-3]
        for locale_path in settings.LOCALE_PATHS
        for catalogue in Path(locale_path).glob("*/LC_MESSAGES/django.po")
        if f'msgid "{settings.SHOP_NAME}"' in catalogue.read_text(encoding="utf-8")
    ]

    assert not carrying, f"{settings.SHOP_NAME} is a name, not a message: {carrying}"


@pytest.mark.django_db
def test_a_page_title_carries_the_name(client: Client) -> None:
    response = client.get(reverse("cart:detail"))

    assert f"· {settings.SHOP_NAME}</title>" in response.content.decode()
