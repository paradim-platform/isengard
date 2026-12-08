"""Migration 0009 deletes the OHIF viewer tokens, then the kind that told them apart from the integration tokens."""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

BEFORE = [('albums', '0008_project_description_2000')]
AFTER = [('albums', '0009_remove_viewer_tokens')]


class TestRemoveViewerTokensMigration(TransactionTestCase):
    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        self.migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())

    def test_migration_deletes_viewer_tokens(self):
        apps = self.migrate(BEFORE)
        user = apps.get_model('auth', 'User').objects.create(username='creator')
        project = apps.get_model('albums', 'Project').objects.create(name='Project')
        album = apps.get_model('albums', 'Album').objects.create(name='Album', category='acquisition', project=project, album_id='mig00001')
        Token = apps.get_model('albums', 'Token')
        common = {'album': album, 'created_by': user, 'expiration_date': timezone.now()}
        Token.objects.create(hash_token='viewer', description='OHIF viewer (creator)', kind='viewer', **common)
        Token.objects.create(hash_token='integration', description='pipeline', kind='integration', **common)

        apps = self.migrate(AFTER)

        self.assertEqual(list(apps.get_model('albums', 'Token').objects.values_list('hash_token', flat=True)), ['integration'])
