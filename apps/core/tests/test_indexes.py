"""DB-01 and DB-02: the indexes of the study lists exist once migrated, on SQLite (tests, development) as on PostgreSQL."""

from unittest import skipUnless

from django.db import connection
from django.test import TestCase


def _indexes(table: str) -> dict[str, list[str]]:
    with connection.cursor() as cursor:
        constraints = connection.introspection.get_constraints(cursor, table)
    return {name: info['columns'] for name, info in constraints.items() if info['index']}


class TestStudyListIndexes(TestCase):
    def test_series_indexes(self):
        indexes = _indexes('core_series')
        self.assertEqual(indexes['series_study_modality_idx'], ['study_id', 'modality'])
        self.assertEqual(indexes['series_modality_idx'], ['modality'])
        # series_study_modality_idx starts with study_id: the foreign key has no index of its own any more.
        self.assertEqual([name for name, columns in indexes.items() if columns == ['study_id']], [])

    def test_study_date_index(self):
        self.assertEqual(_indexes('core_study')['study_date_idx'], ['date'])

    @skipUnless(connection.vendor == 'postgresql', 'trigram indexes are PostgreSQL only')
    def test_trigram_indexes(self):
        indexes = _indexes('core_study')
        for column in ('patient_id', 'patient_name', 'description', 'accession_number'):
            self.assertIn(f'study_{column}_trgm_idx', indexes)

    @skipUnless(connection.vendor == 'sqlite', 'SQLite has no GIN index')
    def test_no_trigram_index_on_sqlite(self):
        self.assertFalse([name for name in _indexes('core_study') if name.endswith('_trgm_idx')])


class TestTrigramMigrationWithoutExtension(TestCase):
    """A role that may not create pg_trgm: the migration creates no index, says so, and does not fail."""

    def test_extension_refused(self):
        import importlib
        from unittest.mock import MagicMock

        migration = importlib.import_module('apps.core.migrations.0003_trigram')
        cursor = MagicMock()
        cursor.fetchone.return_value = None
        executed = []

        def execute(sql, *args):
            executed.append(sql)
            if sql.startswith('CREATE EXTENSION'):
                raise PermissionError('permission denied to create extension "pg_trgm"')

        cursor.execute.side_effect = execute
        schema_editor = MagicMock()
        schema_editor.connection.vendor = 'postgresql'
        schema_editor.connection.cursor.return_value.__enter__.return_value = cursor

        with self.assertLogs('apps.core.migrations.0003_trigram', 'WARNING'):
            migration.create_trigram_indexes(None, schema_editor)

        self.assertFalse([sql for sql in executed if sql.startswith('CREATE INDEX')])
