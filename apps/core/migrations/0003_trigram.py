# DB-02 of docs/roadmap-2026-11-analyse-optimisations.md: trigram indexes for the contains searches, PostgreSQL only.
#
# The study search (apps.albums.services.study_search) and the filters of the study lists (study_filters) look for a part
# of a value with ``icontains``, which Django writes ``UPPER("core_study"."patient_id"::text) LIKE UPPER('%term%')`` on
# PostgreSQL: no btree index helps, every search reads the whole table. A GIN index of trigrams on that very expression
# makes it an index scan, for any term of 3 characters or more.
#
# The extension pg_trgm is created if missing. The database role may lack the right to create it: the migration then
# creates nothing and says so, the searches stay correct, only slower; a DBA runs ``CREATE EXTENSION pg_trgm;`` and the
# migration is run again (``migrate core 0002`` then ``migrate``). The indexes are not in the model state: SQLite has no GIN.

import logging

from django.db import migrations

logger = logging.getLogger(__name__)

# The columns of the study search (study_search.SEARCHED_FIELDS); the filters of the lists use the first three.
COLUMNS = ('patient_id', 'patient_name', 'description', 'accession_number')


def _index_name(column: str) -> str:
    return f'study_{column}_trgm_idx'


def create_trigram_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")
        if cursor.fetchone() is None:
            try:
                cursor.execute('CREATE EXTENSION IF NOT EXISTS pg_trgm')
            except Exception as exc:  # A role without the right to create it: a DBA creates it, the search stays correct meanwhile.
                logger.warning('pg_trgm could not be created (%s): the study searches will not use trigram indexes.', exc)
                print(f'\n  pg_trgm could not be created ({exc}): no trigram index. Run CREATE EXTENSION pg_trgm; then migrate core 0002 and migrate.')
                return
        for column in COLUMNS:
            # The expression Django writes for icontains, so that the planner matches it.
            cursor.execute(f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {_index_name(column)} ON core_study USING gin ((UPPER({column}::text)) gin_trgm_ops)')
        cursor.execute('ANALYZE core_study')


def drop_trigram_indexes(apps, schema_editor):
    """The extension is kept: other databases objects may use it."""
    if schema_editor.connection.vendor != 'postgresql':
        return
    with schema_editor.connection.cursor() as cursor:
        for column in COLUMNS:
            cursor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {_index_name(column)}')


class Migration(migrations.Migration):
    # CREATE INDEX CONCURRENTLY cannot run in a transaction.
    atomic = False

    dependencies = [
        ('core', '0002_indexes'),
    ]

    operations = [
        migrations.RunPython(create_trigram_indexes, drop_trigram_indexes),
    ]
