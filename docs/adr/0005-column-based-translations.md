# 5. Column-based translations for uk, ru and en

Status: accepted (2026-08-28)

## Context

Product names, descriptions and category names are shown in Ukrainian, Russian and
English. Two established approaches exist in Django: `django-parler` keeps translations
in a side table, and `django-modeltranslation` adds one column per language to the
original table.

The catalogue listing is the most requested page in the shop and the one whose latency
matters most.

## Decision

`django-modeltranslation`. Translated fields become `name_uk`, `name_ru`, `name_en` on
the same row.

URLs are language-prefixed through `i18n_patterns`, with `hreflang` and canonical tags
so the three versions are not treated as duplicates by search engines.

The slug is not translated. One product has one slug, and the three language versions of
its page differ only by the path prefix. Translating it would turn a single unique
constraint into one per language column, oblige an editor to fill three slugs for every
product, and leave a product whose Russian slug was never filled unreachable from `/ru/`
— because the query rewriting that picks the right column has no fallback the way
attribute reads do. Keywords in a URL carry little weight next to `hreflang` and a
translated title, so the cost was not buying anything.

Brand names are not translated either. A manufacturer is spelled the same in all three
languages.

## Consequences

Rendering a product list needs no join and no prefetch for translations, and existing
indexes keep working.

Adding a language means a migration that adds columns to every translated model. With
three languages fixed and no fourth planned that is an acceptable trade. If the set of
languages ever becomes dynamic, this decision has to be revisited.

A shared slug gives up whatever a Ukrainian or Russian keyword in the path would have
been worth. It buys back a URL that exists in every language the moment the product does,
which is the failure that would actually have cost traffic.

A missing translation falls back to Ukrainian rather than rendering empty. A product card
in the wrong language is readable; a product card with no name is not. The fallback hides
untranslated content instead of reporting it, so completeness has to be checked by
looking, not by waiting for something to break.

Translating a treebeard model costs one override of a private method. modeltranslation
rewrites `F()` expressions by descending through an expression and assigning to its sides;
treebeard repairs a branch by writing `depth` as a `Transform` whose left side is
read-only, and the descent raises. `CategoryQuerySet` stops the descent at a `Transform`,
which is safe only because nothing in a tree maintenance expression names a translated
column. The dependency is therefore capped below the next minor version, and a test that
moves a branch is what would report the day that stops being true.

Full-text search needs a vector per language. PostgreSQL ships no Ukrainian
configuration, so Ukrainian uses `unaccent` with the `simple` configuration plus trigram
matching, while Russian and English use their built-in configurations.
