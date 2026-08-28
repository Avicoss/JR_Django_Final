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

## Consequences

Rendering a product list needs no join and no prefetch for translations, and existing
indexes keep working.

Adding a language means a migration that adds columns to every translated model. With
three languages fixed and no fourth planned that is an acceptable trade. If the set of
languages ever becomes dynamic, this decision has to be revisited.

Full-text search needs a vector per language. PostgreSQL ships no Ukrainian
configuration, so Ukrainian uses `unaccent` with the `simple` configuration plus trigram
matching, while Russian and English use their built-in configurations.
