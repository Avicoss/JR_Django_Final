from django.contrib.postgres.operations import TrigramExtension, UnaccentExtension
from django.db import migrations

# Both the generated search vectors and the index expressions behind them have to be
# immutable, and unaccent() is only STABLE because the dictionary it uses can be swapped
# at run time. Naming the dictionary in the two-argument form removes that dependency,
# so the wrapper can be declared IMMUTABLE truthfully rather than by assertion. The
# schema qualification matters: a generated column is evaluated with a search_path we do
# not control.
CREATE_IMMUTABLE_UNACCENT = """
    CREATE FUNCTION immutable_unaccent(text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT AS $$
        SELECT public.unaccent('public.unaccent', $1)
    $$
"""

DROP_IMMUTABLE_UNACCENT = "DROP FUNCTION immutable_unaccent(text)"


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0002_translation_columns"),
    ]

    operations = [
        UnaccentExtension(),
        TrigramExtension(),
        migrations.RunSQL(
            sql=CREATE_IMMUTABLE_UNACCENT,
            reverse_sql=DROP_IMMUTABLE_UNACCENT,
        ),
    ]
