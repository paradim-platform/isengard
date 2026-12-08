"""Migration operations that adapt to the database: PostgreSQL in production, SQLite in development and in the tests."""

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db.migrations.operations import AddIndex


class AddIndexConcurrentlyOnPostgres(AddIndexConcurrently):
    """``AddIndex`` that builds the index with ``CREATE INDEX CONCURRENTLY`` on PostgreSQL, so that the table stays writable
    while it builds, and with a plain ``CREATE INDEX`` elsewhere (SQLite knows no CONCURRENTLY).

    The migration must set ``atomic = False``: PostgreSQL refuses CONCURRENTLY inside a transaction. A build that fails
    halfway leaves an INVALID index on PostgreSQL: drop it (``DROP INDEX CONCURRENTLY <name>``) and migrate again.
    """

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == 'postgresql':
            super().database_forwards(app_label, schema_editor, from_state, to_state)
        else:
            AddIndex.database_forwards(self, app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == 'postgresql':
            super().database_backwards(app_label, schema_editor, from_state, to_state)
        else:
            AddIndex.database_backwards(self, app_label, schema_editor, from_state, to_state)

    def describe(self):
        return f'Create index {self.index.name} on model {self.model_name} (CONCURRENTLY on PostgreSQL)'


def analyze_on_postgres(*tables: str):
    """A ``RunPython`` function that refreshes the planner's statistics of ``tables`` on PostgreSQL, so that the new indexes
    or columns are planned for right away rather than after the next autovacuum. Nothing to do on SQLite."""

    def analyze(apps, schema_editor):
        if schema_editor.connection.vendor == 'postgresql':
            for table in tables:
                schema_editor.execute(f'ANALYZE {schema_editor.quote_name(table)}')

    return analyze
