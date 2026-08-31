from django.db import migrations, models
from django.db.models import F

# Reading a translated attribute never looks at the original column, so a row written
# before this migration would render with an empty name. The original column already
# holds Ukrainian, which is the language the columns fall back to.
BACKFILL = [
    ("Category", "name"),
    ("Product", "name"),
    ("Product", "description"),
    ("ProductVariant", "name"),
    ("ProductImage", "alt_text"),
]


def copy_into_ukrainian_columns(apps, schema_editor):
    for model_name, field_name in BACKFILL:
        model = apps.get_model("catalog", model_name)
        model.objects.filter(**{f"{field_name}_uk__isnull": True}).update(
            **{f"{field_name}_uk": F(field_name)}
        )


class Migration(migrations.Migration):

    dependencies = [
        ('catalog', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='category',
            name='name_en',
            field=models.CharField(max_length=150, null=True),
        ),
        migrations.AddField(
            model_name='category',
            name='name_ru',
            field=models.CharField(max_length=150, null=True),
        ),
        migrations.AddField(
            model_name='category',
            name='name_uk',
            field=models.CharField(max_length=150, null=True),
        ),
        migrations.AddField(
            model_name='product',
            name='description_en',
            field=models.TextField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='product',
            name='description_ru',
            field=models.TextField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='product',
            name='description_uk',
            field=models.TextField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='product',
            name='name_en',
            field=models.CharField(max_length=200, null=True),
        ),
        migrations.AddField(
            model_name='product',
            name='name_ru',
            field=models.CharField(max_length=200, null=True),
        ),
        migrations.AddField(
            model_name='product',
            name='name_uk',
            field=models.CharField(max_length=200, null=True),
        ),
        migrations.AddField(
            model_name='productimage',
            name='alt_text_en',
            field=models.CharField(max_length=200, null=True),
        ),
        migrations.AddField(
            model_name='productimage',
            name='alt_text_ru',
            field=models.CharField(max_length=200, null=True),
        ),
        migrations.AddField(
            model_name='productimage',
            name='alt_text_uk',
            field=models.CharField(max_length=200, null=True),
        ),
        migrations.AddField(
            model_name='productvariant',
            name='name_en',
            field=models.CharField(max_length=100, null=True),
        ),
        migrations.AddField(
            model_name='productvariant',
            name='name_ru',
            field=models.CharField(max_length=100, null=True),
        ),
        migrations.AddField(
            model_name='productvariant',
            name='name_uk',
            field=models.CharField(max_length=100, null=True),
        ),
        migrations.RunPython(copy_into_ukrainian_columns, migrations.RunPython.noop),
    ]
