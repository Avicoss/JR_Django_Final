from django.db import migrations

# A refund may not send back more than the payment it belongs to received. That is a
# statement about two rows in two tables, which a CHECK constraint cannot make: CHECK
# sees the row being written and nothing else. Copying the payment's amount onto the
# refund would make it same-row and also make it a lie waiting to happen, so the rule is
# stated where the database can actually evaluate it.
#
# The trigger raises with ERRCODE 23514 and names itself in the CONSTRAINT diagnostic,
# so callers see a psycopg CheckViolation -- an IntegrityError like any other constraint
# refusal -- carrying a constraint name they can recognise, rather than a generic error
# whose only distinguishing feature is its English text.
#
# The payment row is read without a lock on purpose. Payment.amount is written once, by
# the webhook that records the notification, and never updated; taking FOR SHARE here
# would add a second lock order to a system that has exactly one (the order row, then
# its stock rows) for no invariant it does not already hold.
CREATE_REFUND_CAP = """
CREATE FUNCTION refund_refuse_over_payment() RETURNS trigger AS $$
DECLARE
    paid numeric;
BEGIN
    SELECT amount INTO paid FROM payments_payment WHERE id = NEW.payment_id;
    IF NEW.amount > paid THEN
        RAISE EXCEPTION
            'A refund of % cannot exceed the % the payment received.', NEW.amount, paid
            USING ERRCODE = 'check_violation', CONSTRAINT = 'refund_within_payment';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER refund_within_payment
    BEFORE INSERT OR UPDATE ON payments_refund
    FOR EACH ROW EXECUTE FUNCTION refund_refuse_over_payment();
"""

DROP_REFUND_CAP = """
DROP TRIGGER refund_within_payment ON payments_refund;
DROP FUNCTION refund_refuse_over_payment();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("payments", "0004_refund"),
    ]

    operations = [
        migrations.RunSQL(sql=CREATE_REFUND_CAP, reverse_sql=DROP_REFUND_CAP),
    ]
