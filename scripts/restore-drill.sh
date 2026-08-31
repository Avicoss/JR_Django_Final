#!/usr/bin/env bash
#
# Take a dump of a database in the Compose stack, restore it into a scratch database,
# and prove the two are the same database. A backup nobody has restored is not a backup.
#
# The dump flags here are the ones deploy/base/backup-cronjob.yaml writes with. That
# matters more than it looks: a drill that rehearses a different command proves the
# different command works.
#
# What is checked, and why each check is here rather than trusting the exit status:
#
#   1. pg_restore --exit-on-error completes. Without that flag pg_restore reports errors
#      and carries on, and a database missing a constraint restores "successfully".
#   2. The schema, dumped from both and compared byte for byte. One diff covers every
#      check constraint, the append-only trigger and the refund cap (ADR 0003, and
#      payments/migrations/0005), the functional unique index on lower(email) (ADR 0008),
#      the extensions, immutable_unaccent, the generated column definitions and the
#      sequence ownerships -- including a trigger restored in a disabled state, which
#      pg_dump records and a check for mere existence would pass.
#   3. Row counts, per table, for every table. What (2) cannot see is missing rows.
#   4. The full-text search vectors, compared by checksum. These are the one part of the
#      data that is NOT in the dump: pg_dump omits generated columns and PostgreSQL
#      recomputes them as the rows load, which needs the unaccent extension, its rules
#      file and immutable_unaccent all present and identical on the target. A restore
#      onto a host whose unaccent.rules differ produces a database that passes every
#      other check here and quietly returns different search results.
#   5. The application itself, over HTTP, against the restored copy: migrate --check for
#      the schema being at the head of the migration graph, then the storefront and a
#      search that can only answer through the recomputed vectors and their GIN index.
#
# Nothing here is allowed to make the restore easier by loosening anything. In
# particular pg_restore --disable-triggers is not used and must not be: it would turn
# the ledger guard off for the load, and a drill that switches off the thing it is meant
# to be checking has proved nothing.
#
# Usage:  scripts/restore-drill.sh [source-database]
set -euo pipefail

# Git Bash rewrites anything that looks like an absolute path when it is passed to a
# program as an argument, which turns /tmp/restore-drill.dump into a Windows path before
# the container ever sees it. No effect anywhere else.
export MSYS_NO_PATHCONV=1

SOURCE_DB=${1:-shop}
SCRATCH_DB=${SCRATCH_DB:-restore_drill}
DB_USER=${POSTGRES_USER:-shop}
DB_PASSWORD=${POSTGRES_PASSWORD:-shop}
DUMP_PATH=/tmp/restore-drill.dump
APP_PORT=8001

# `db` and not `pgbouncer`, throughout. CREATE DATABASE cannot run inside a transaction
# and so cannot run through a transaction pooler at all, and pg_dump sets session state
# the pooler makes no promise about -- the same reason deploy/base/backup-cronjob.yaml
# is given a direct connection. The one step below that does go through the pooler is
# the application, because that is how the application really runs.
db() { docker compose exec -T db "$@"; }

step() { printf '\n=== %s\n' "$1"; }

step "Dump ${SOURCE_DB}"
db pg_dump --username="$DB_USER" --dbname="$SOURCE_DB" \
    --format=custom --create --file="$DUMP_PATH"
db pg_restore --list "$DUMP_PATH" | sed -n '2,6p'

step "Restore into ${SCRATCH_DB}"
db psql --username="$DB_USER" --dbname=postgres --quiet \
    --command="DROP DATABASE IF EXISTS ${SCRATCH_DB} WITH (FORCE)" \
    --command="CREATE DATABASE ${SCRATCH_DB} OWNER ${DB_USER}"
db pg_restore --username="$DB_USER" --dbname="$SCRATCH_DB" --exit-on-error "$DUMP_PATH"
echo "pg_restore finished with no errors"

step "Compare the schema"
# --no-owner and --no-acl only so that the comparison survives a scratch database owned
# by somebody else; everything they suppress is identical here anyway. The grep drops
# pg_dump's \restrict marker, which carries a random nonce and differs between two dumps
# of the same database.
for pair in "$SOURCE_DB:/tmp/schema-source.sql" "$SCRATCH_DB:/tmp/schema-restored.sql"; do
    db sh -c "pg_dump --username=$DB_USER --dbname=${pair%%:*} --schema-only --no-owner --no-acl \
        | grep -v -e restrict > ${pair#*:}"
done
db diff -u /tmp/schema-source.sql /tmp/schema-restored.sql
echo "schema identical: $(db sh -c 'wc -l < /tmp/schema-source.sql' | tr -d '[:space:]') lines of DDL"

step "Compare row counts"
# query_to_xml runs one count per table without the script having to know the table list.
COUNTS="SELECT table_name,
       (xpath('/row/c/text()',
              query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name),
                           false, true, '')))[1]::text::bigint
  FROM information_schema.tables
 WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
 ORDER BY table_name"
for pair in "$SOURCE_DB:/tmp/rows-source.txt" "$SCRATCH_DB:/tmp/rows-restored.txt"; do
    db sh -c "psql --username=$DB_USER --dbname=${pair%%:*} --tuples-only --no-align \
        --field-separator='|' --command=\"$COUNTS\" > ${pair#*:}"
done
db diff -u /tmp/rows-source.txt /tmp/rows-restored.txt
db sh -c 'awk -F"|" "{tables += 1; rows += \$2} END {print \"row counts identical: \" tables \" tables, \" rows \" rows\"}" /tmp/rows-source.txt'

step "Compare the generated search vectors"
VECTORS="SELECT md5(string_agg(search_vector_uk::text || search_vector_ru::text || search_vector_en::text,
                               chr(10) ORDER BY id))
           FROM catalog_product"
source_vectors=$(db psql --username="$DB_USER" --dbname="$SOURCE_DB" -tAc "$VECTORS")
restored_vectors=$(db psql --username="$DB_USER" --dbname="$SCRATCH_DB" -tAc "$VECTORS")
if [ "$source_vectors" != "$restored_vectors" ]; then
    echo "search vectors differ: ${source_vectors} vs ${restored_vectors}" >&2
    echo "the dump does not carry them; they are recomputed on restore, so the target's" >&2
    echo "unaccent rules or text search configuration are not the source's" >&2
    exit 1
fi
echo "search vectors identical, recomputed on restore: ${source_vectors}"

step "Run the application against ${SCRATCH_DB}"
# Through the pooler, because that is how every process in this project reaches the
# database (ADR 0015) and a drill that proved the application works on a connection it
# never uses would be proving the wrong thing. docker/pgbouncer/pgbouncer.ini routes any
# database name, so the scratch database needs nothing added to it.
docker compose exec -T \
    -e DATABASE_URL="postgres://${DB_USER}:${DB_PASSWORD}@pgbouncer:6432/${SCRATCH_DB}" \
    web sh -c "
set -eu
python manage.py migrate --check
echo 'migrate --check: the restored schema is at the head of the migration graph'
python manage.py runserver 0.0.0.0:${APP_PORT} --noreload --skip-checks >/tmp/drill-server.log 2>&1 &
trap 'kill \$!' EXIT
for attempt in \$(seq 1 30); do
    python -c \"import urllib.request; urllib.request.urlopen('http://localhost:${APP_PORT}/uk/')\" 2>/dev/null && break
    sleep 1
done
python - <<'PY'
import urllib.parse
import urllib.request

# One page that only needs ordinary rows and one that cannot answer without the
# recomputed search vectors and the GIN indexes over them.
TERM = 'котушка'
PAGES = (('/uk/', 'Каталог'), ('/uk/search/?q=' + urllib.parse.quote(TERM), TERM))

for path, expected in PAGES:
    body = urllib.request.urlopen('http://localhost:${APP_PORT}' + path).read().decode()
    if expected not in body:
        raise SystemExit('GET %s did not render %r' % (path, expected))
    print('GET %s -> %d bytes, rendered %r' % (path, len(body), expected))
PY
"

step "Clean up"
if [ "${KEEP_SCRATCH:-}" = "1" ]; then
    echo "${SCRATCH_DB} kept (KEEP_SCRATCH=1)"
else
    db psql --username="$DB_USER" --dbname=postgres --quiet \
        --command="DROP DATABASE ${SCRATCH_DB} WITH (FORCE)"
    echo "${SCRATCH_DB} dropped; re-run with KEEP_SCRATCH=1 to keep it for a look around"
fi
db rm -f "$DUMP_PATH"

printf '\nRestore drill passed: %s was dumped, restored into %s, and the two matched.\n' \
    "$SOURCE_DB" "$SCRATCH_DB"
