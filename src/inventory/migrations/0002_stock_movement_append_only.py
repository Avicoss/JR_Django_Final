from django.db import migrations

# The ledger is the source of truth for every stock number in the shop (ADR 0003).
# Model.save() refuses to rewrite a stored movement, but QuerySet.update(),
# bulk_update() and raw SQL never reach it, so the rule is restated where nothing can
# route around it. DELETE stays allowed on purpose: StockItem and StockMovement cascade
# from the variant, and blocking deletes here would make a variant undeletable. Keeping
# a variant alive because it was once sold is the ordering module's job, not this one's.
CREATE_APPEND_ONLY_GUARD = """
CREATE FUNCTION stock_movement_refuse_update() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION
        'The stock ledger is append-only: a movement that is already stored cannot be '
        'changed. Record a compensating movement instead.'
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER stock_movement_append_only
    BEFORE UPDATE ON inventory_stockmovement
    FOR EACH ROW EXECUTE FUNCTION stock_movement_refuse_update();
"""

DROP_APPEND_ONLY_GUARD = """
DROP TRIGGER stock_movement_append_only ON inventory_stockmovement;
DROP FUNCTION stock_movement_refuse_update();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=CREATE_APPEND_ONLY_GUARD,
            reverse_sql=DROP_APPEND_ONLY_GUARD,
        ),
    ]
