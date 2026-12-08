"""Migration 0010 adds can_export, the permission of the CSV and Excel exports, to whoever held can_download, which they required until then."""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [('albums', '0009_remove_viewer_tokens')]
AFTER = [('albums', '0010_album_membership_can_export')]


class TestCanExportMigration(TransactionTestCase):
    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        self.migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())

    def test_downloaders_keep_exporting(self):
        apps = self.migrate(BEFORE)
        User = apps.get_model('auth', 'User')
        project = apps.get_model('albums', 'Project').objects.create(name='Project')
        album = apps.get_model('albums', 'Album').objects.create(name='Album', category='acquisition', project=project, album_id='mig00002')
        AlbumMembership = apps.get_model('albums', 'AlbumMembership')
        AlbumMembership.objects.create(album=album, user=User.objects.create(username='downloader'), can_download=True)
        AlbumMembership.objects.create(album=album, user=User.objects.create(username='uploader'), can_upload=True)

        apps = self.migrate(AFTER)

        exporters = apps.get_model('albums', 'AlbumMembership').objects.filter(can_export=True).values_list('user__username', flat=True)
        self.assertEqual(list(exporters), ['downloader'])
