from decimal import Decimal
from typing import Any

from factory.declarations import LazyAttribute, Sequence, SubFactory
from factory.django import DjangoModelFactory

from catalog.models import Brand, Category, Product, ProductImage, ProductVariant


class CategoryFactory(DjangoModelFactory[Category]):
    class Meta:
        model = Category

    name = Sequence(lambda n: f"Category {n}")
    slug = Sequence(lambda n: f"category-{n}")

    @classmethod
    def _create(cls, model_class: type[Category], *args: Any, **kwargs: Any) -> Category:
        # A tree node is never built by the constructor: add_root and add_child fill
        # path, depth and numchild, and a node saved without them corrupts the tree.
        parent: Category | None = kwargs.pop("parent", None)
        if parent is None:
            root: Category = model_class.objects.add_root(kwargs)
            return root
        child: Category = model_class.objects.add_child(parent, kwargs)
        return child


class BrandFactory(DjangoModelFactory[Brand]):
    class Meta:
        model = Brand

    name = Sequence(lambda n: f"Brand {n}")
    slug = Sequence(lambda n: f"brand-{n}")


class ProductFactory(DjangoModelFactory[Product]):
    class Meta:
        model = Product

    name = Sequence(lambda n: f"Feeder rod {n}")
    slug = Sequence(lambda n: f"feeder-rod-{n}")
    description = "Three-piece feeder rod with three quiver tips."
    category = SubFactory(CategoryFactory)
    brand = SubFactory(BrandFactory)


class ProductVariantFactory(DjangoModelFactory[ProductVariant]):
    class Meta:
        model = ProductVariant

    product = SubFactory(ProductFactory)
    sku = Sequence(lambda n: f"SKU-{n:05d}")
    name = "3.60 m, 120 g"
    price = Decimal("2450.00")
    attributes = LazyAttribute(lambda _: {"length_m": 3.6, "casting_weight_g": 120})


class ProductImageFactory(DjangoModelFactory[ProductImage]):
    class Meta:
        model = ProductImage

    product = SubFactory(ProductFactory)
    image = "products/feeder-rod.jpg"
    alt_text = "Feeder rod with three quiver tips"
