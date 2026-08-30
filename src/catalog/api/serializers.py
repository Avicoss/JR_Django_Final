"""What the catalogue looks like as JSON, read straight off catalog.selectors' queries.

Nothing here decides what is active, what a product's price is or what a search term
matches -- list_catalog_products, list_search_results and get_storefront_products
already answer all of that, the same way for the storefront and for this. A field
declared here only reshapes a value the selector already produced; it never queries on
its own account, with the one necessary exception of a variant's stock figure, itself
read through catalog.selectors.list_variants_with_stock and not recomputed here.
"""

from typing import Any, cast

from rest_framework import serializers

from catalog.models import Product, ProductImage, ProductVariant
from catalog.selectors import list_variants_with_stock


class ProductImageSerializer(serializers.ModelSerializer[ProductImage]):
    class Meta:
        model = ProductImage
        fields = ["image", "alt_text"]


class ProductVariantSerializer(serializers.ModelSerializer[ProductVariant]):
    """The sellable unit (ADR 0009): SKU, price and how many the ledger allows today.

    quantity_available is not a model field; it is annotated by
    catalog.selectors.list_variants_with_stock, and this serializer only ever runs over
    a queryset built by that call.
    """

    quantity_available = serializers.IntegerField(read_only=True)

    class Meta:
        model = ProductVariant
        fields = ["sku", "name", "price", "attributes", "quantity_available"]


class ProductListSerializer(serializers.ModelSerializer[Product]):
    """One row of GET /api/products/, the card the catalogue grid shows.

    price and in_stock read the min_price and has_stock annotations
    catalog.selectors._with_catalog_annotations puts on every listing and search
    queryset; there is no other source for either figure in this serializer.
    """

    brand = serializers.CharField(source="brand.name", default=None, read_only=True)
    category = serializers.CharField(source="category.name", read_only=True)
    price = serializers.DecimalField(
        source="min_price", max_digits=12, decimal_places=2, read_only=True
    )
    in_stock = serializers.BooleanField(source="has_stock", read_only=True)

    class Meta:
        model = Product
        fields = ["id", "slug", "name", "brand", "category", "price", "in_stock"]


class ProductDetailSerializer(serializers.ModelSerializer[Product]):
    """GET /api/products/<id>/: the product page's own data, variants included."""

    brand = serializers.CharField(source="brand.name", default=None, read_only=True)
    category = serializers.CharField(source="category.name", read_only=True)
    images = ProductImageSerializer(many=True, read_only=True)
    variants = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = ["id", "slug", "name", "description", "brand", "category", "images", "variants"]

    def get_variants(self, product: Product) -> list[dict[str, Any]]:
        variants = list_variants_with_stock(product)
        # many=True hands back a ListSerializer at runtime, whose .data is a ReturnList,
        # but the stubs type .data from ProductVariantSerializer's own declaration
        # (ReturnDict) because Serializer.__new__ switching classes on many=True is not
        # something the type checker can see through.
        return cast("list[dict[str, Any]]", ProductVariantSerializer(variants, many=True).data)
