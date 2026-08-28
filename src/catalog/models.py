"""The catalogue. A product is the card a customer reads, a variant is what they buy."""

from typing import Any, ClassVar, Self, TypeVar

from django.conf import settings
from django.db import models
from django.db.models import Transform
from treebeard.mp_tree import MP_Node, MP_NodeManager, MP_NodeQuerySet

from core.models import TimestampedModel
from core.money import Money

_ActiveModelT = TypeVar("_ActiveModelT", bound=models.Model)


class ActiveQuerySet(models.QuerySet[_ActiveModelT]):
    """Everything the storefront shows is filtered through active() first."""

    def active(self) -> Self:
        return self.filter(is_active=True)


class ActiveManager(models.Manager[_ActiveModelT]):
    """The manager half of ActiveQuerySet, written out rather than built by as_manager().

    modeltranslation replaces the manager class of a registered model with one it builds
    at import time, and django-stubs cannot map a class with no importable name back to
    a type. A named class and a declared attribute give it one; Category already carries
    a written-out manager, for a different reason.
    """

    def get_queryset(self) -> ActiveQuerySet[_ActiveModelT]:
        return ActiveQuerySet(self.model, using=self._db)

    def active(self) -> ActiveQuerySet[_ActiveModelT]:
        return self.get_queryset().active()


# Category cannot reuse ActiveQuerySet: it has to descend from treebeard's queryset,
# which brings the cascading delete that keeps the tree free of orphans.
class CategoryQuerySet(MP_NodeQuerySet):
    def active(self) -> Self:
        return self.filter(is_active=True)

    def _rewrite_f(self, expression: Any) -> Any:
        """Stop modeltranslation from walking into an expression it cannot rewrite.

        modeltranslation looks for F() inside a filter or update value by descending
        through lhs and rhs and assigning to them. treebeard writes depth as
        Length("path") / steplen when it moves or repairs a branch, and Transform.lhs is
        a read-only property, so the descent raises AttributeError and the move fails.
        Nothing in a tree maintenance expression names a translated column.
        """
        if isinstance(expression, Transform):
            return expression
        # The method arrives with the multilingual queryset class modeltranslation
        # builds around this one at registration time.
        return super()._rewrite_f(expression)  # type: ignore[misc]


class CategoryManager(MP_NodeManager):
    # The tree API lives on the manager, so active() is added to it rather than put in
    # its place: a plain manager would take get_root_nodes, add_child and move with it.
    def get_queryset(self) -> CategoryQuerySet:
        return CategoryQuerySet(self.model, using=self._db).order_by("path")

    def active(self) -> CategoryQuerySet:
        return self.get_queryset().active()


# MP_Node comes first so that treebeard's manager, Meta and tree methods win the MRO;
# TimestampedModel only contributes two fields.
class Category(MP_Node, TimestampedModel):
    """A node of the catalogue tree, stored as a materialized path (django-treebeard)."""

    name = models.CharField(max_length=150)
    # The slug is unique across the whole tree, not within a parent: a category URL is
    # /category/<slug>/ and carries no ancestors, so two branches cannot share one.
    slug = models.SlugField(max_length=150, unique=True)
    is_active = models.BooleanField(default=True)

    objects: ClassVar[CategoryManager] = CategoryManager()

    class Meta:
        verbose_name_plural = "categories"

    def __str__(self) -> str:
        return self.name


class Brand(models.Model):
    """A manufacturer. Customers filter by it and it gets a page of its own."""

    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=100, unique=True)
    is_active = models.BooleanField(default=True)

    objects = ActiveManager["Brand"]()

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Product(TimestampedModel):
    """The catalogue entry. It carries no price; its variants do (ADR 0009)."""

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    description = models.TextField(blank=True)
    # PROTECT on both: a category or a brand that still has products is a mistake to
    # refuse, not a cascade to run.
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    brand = models.ForeignKey(
        Brand, on_delete=models.PROTECT, related_name="products", null=True, blank=True
    )
    is_active = models.BooleanField(default=True)

    objects = ActiveManager["Product"]()

    def __str__(self) -> str:
        return self.name


class ProductVariant(models.Model):
    """The sellable unit. The cart, the order and the stock ledger all point here."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="variants")
    sku = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=100)
    price = models.DecimalField(max_digits=12, decimal_places=2)
    # Spool size, line diameter, hook number. Unvalidated by design (ADR 0009); the
    # controlled vocabulary arrives with the faceted filtering that would need it.
    attributes = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)

    objects = ActiveManager["ProductVariant"]()

    class Meta:
        # A total order, for the same reason ProductImage has one: the card, the admin
        # inline and the serializer all read product.variants and a customer who
        # reloads must not be shown the line diameters in a new sequence.
        ordering = ["name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(price__gte=0), name="variant_price_not_negative"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.sku} {self.name}"

    @property
    def price_money(self) -> Money:
        return Money(self.price, settings.SHOP_CURRENCY)


class ProductImage(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    # 100 characters is the Django default and a long original file name overruns it
    # under the products/ prefix, which fails on write rather than on upload.
    image = models.ImageField(upload_to="products/", max_length=255)
    # Required: the text is read out to a customer using a screen reader and indexed by
    # search engines, and an image nobody described is an image nobody can find.
    alt_text = models.CharField(max_length=200)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        # The first image is the main one, so the order has to be total: two images
        # sharing a sort_order would otherwise trade places between requests.
        ordering = ["sort_order", "id"]

    def __str__(self) -> str:
        return self.alt_text
