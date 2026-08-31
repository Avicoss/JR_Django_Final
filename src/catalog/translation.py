"""Which catalogue fields get a column per language (ADR 0005).

The slug is deliberately absent: one product has one slug and the three language
versions of its page differ only by the path prefix. Brand is absent for the same kind
of reason -- a manufacturer is spelled the same in all three languages.
"""

from modeltranslation.translator import TranslationOptions, register

from catalog.models import Category, Product, ProductImage, ProductVariant


@register(Category)
class CategoryTranslationOptions(TranslationOptions):
    fields = ("name",)


@register(Product)
class ProductTranslationOptions(TranslationOptions):
    fields = ("name", "description")


@register(ProductVariant)
class ProductVariantTranslationOptions(TranslationOptions):
    # A variant name is sometimes a measurement and sometimes a word: "0.20 mm" reads
    # the same everywhere, "left-hand retrieve" does not, and only the editor can tell
    # them apart.
    fields = ("name",)


@register(ProductImage)
class ProductImageTranslationOptions(TranslationOptions):
    # A screen reader reads this out and a search engine indexes it, so an untranslated
    # alt text on a Ukrainian page is useless to both.
    fields = ("alt_text",)
