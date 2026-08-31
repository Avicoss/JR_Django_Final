"""Every message a customer or a member of staff reads has a translation, and none of
them is a guess.

Two failures this catches, both of which ship quietly. An empty msgstr renders the
English source, so a Ukrainian customer reads English on a page that looks finished --
seven strings on this storefront did exactly that for most of the project. And
makemessages fills a new entry from whichever old one looks similar and marks it fuzzy:
"Activate the selected products" came back translated as "reject the selected reviews".
compilemessages skips fuzzy entries, so nothing wrong is ever rendered -- which is the
problem, because the catalogue then carries a confident-looking lie that no run of the
suite and no reading of the page will contradict.
"""

from pathlib import Path

import pytest
from django.conf import settings

# The header block, whose msgid is empty and whose msgstr carries the catalogue's own
# metadata. It is the one entry where an empty translation is not a defect.
_HEADER_MSGID = ""

_ENTRY_SEPARATOR = "\n\n"


def _catalogues() -> list[Path]:
    return sorted(
        catalogue
        for locale_path in settings.LOCALE_PATHS
        for catalogue in Path(locale_path).glob("*/LC_MESSAGES/django.po")
    )


def _joined(lines: list[str]) -> str:
    """The contents of a quoted po value, which may be continued over several lines."""
    return "".join(line.strip()[1:-1] for line in lines if line.strip().startswith('"'))


def _entries(catalogue: Path) -> list[tuple[str, list[str], str]]:
    """(msgid, every msgstr of the entry, the entry as written) for one catalogue."""
    entries = []
    for block in catalogue.read_text(encoding="utf-8").split(_ENTRY_SEPARATOR):
        lines = block.splitlines()
        msgid_at = next((i for i, line in enumerate(lines) if line.startswith("msgid ")), None)
        if msgid_at is None:
            continue
        # A plural entry carries msgstr[0], msgstr[1] and, in both of this shop's
        # Slavic languages, msgstr[2]. Every one of them has to be filled.
        msgstr_starts = [i for i, line in enumerate(lines) if line.startswith("msgstr")]
        if not msgstr_starts:
            continue
        msgid = _joined([lines[msgid_at][len("msgid ") :], *lines[msgid_at + 1 : msgstr_starts[0]]])
        translations = []
        for position, start in enumerate(msgstr_starts):
            end = msgstr_starts[position + 1] if position + 1 < len(msgstr_starts) else len(lines)
            head = lines[start].split(" ", 1)[1]
            translations.append(_joined([head, *lines[start + 1 : end]]))
        entries.append((msgid, translations, block))
    return entries


@pytest.mark.parametrize("catalogue", _catalogues(), ids=lambda path: path.parts[-3])
def test_every_message_is_translated(catalogue: Path) -> None:
    untranslated = [
        msgid
        for msgid, translations, _block in _entries(catalogue)
        if msgid != _HEADER_MSGID and not all(translations)
    ]

    assert not untranslated, (
        f"{catalogue.parts[-3]} leaves these untranslated, so the page shows English: "
        f"{untranslated}"
    )


@pytest.mark.parametrize("catalogue", _catalogues(), ids=lambda path: path.parts[-3])
def test_no_message_carries_a_guess_makemessages_made(catalogue: Path) -> None:
    """A fuzzy entry is a translation of a different string that happened to look alike.

    compilemessages leaves it out, so the page falls back to English and nobody sees
    anything wrong -- while the catalogue reads as though the string were done. Either
    correct it and drop the marker, or empty the msgstr and let the test above ask for it.
    """
    guessed = [msgid for msgid, _translations, block in _entries(catalogue) if "#, fuzzy" in block]

    assert not guessed, (
        f"{catalogue.parts[-3]} carries translations makemessages guessed by similarity, "
        f"which compilemessages will silently drop: {guessed}"
    )
