"""DB-05: the materialized path of the albums, the ids of their ancestors, set at creation and read without walking the tree."""

from asgiref.sync import async_to_sync
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.utils import translation

from apps.albums.models import Album, Project
from apps.albums.models.album import MAX_DEPTH, path_ids


class TestAlbumPath(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='Tree')
        cls.root = Album.objects.create(name='Root', category='acquisition', project=cls.project)
        cls.child = Album.objects.create(name='Child', category='algorithm', project=cls.project, parent=cls.root)
        cls.grandchild = Album.objects.create(name='Grandchild', category='human', project=cls.project, parent=cls.child)
        cls.sibling = Album.objects.create(name='Sibling', category='algorithm', project=cls.project, parent=cls.root)
        cls.other_root = Album.objects.create(name='Other root', category='acquisition', project=cls.project)

    def test_paths_name_the_ancestors_root_first(self):
        self.assertEqual(self.root.path, '')
        self.assertEqual(self.child.path, f'{self.root.pk:010d}.')
        self.assertEqual(Album.objects.get(pk=self.grandchild.pk).path, f'{self.root.pk:010d}.{self.child.pk:010d}.')
        self.assertEqual(path_ids(self.grandchild.path), [self.root.pk, self.child.pk])
        self.assertEqual((self.root.depth, self.child.depth, self.grandchild.depth), (0, 1, 2))

    def test_lineage_and_ancestors_need_no_query(self):
        grandchild = Album.objects.get(pk=self.grandchild.pk)
        with self.assertNumQueries(0):
            self.assertEqual(grandchild.lineage_ids, [self.grandchild.pk, self.child.pk, self.root.pk])
            self.assertEqual(grandchild.ancestor_ids, [self.child.pk, self.root.pk])
            self.assertEqual(self.root.lineage_ids, [self.root.pk])

    def test_descendants_in_one_query(self):
        with self.assertNumQueries(1):
            self.assertEqual(set(self.root.descendant_ids()), {self.child.pk, self.grandchild.pk, self.sibling.pk})
        self.assertEqual(async_to_sync(self.child.adescendant_ids)(), [self.grandchild.pk])
        self.assertEqual(self.other_root.descendant_ids(), [])

    def test_a_prefix_of_digits_is_not_a_descendant(self):
        # Album 1's sub-albums start with '0000000001.', which album 10's do not: the separator ends each segment.
        self.assertFalse(Album.objects.filter(path__startswith=self.other_root.subtree_prefix).exists())

    def test_saving_again_keeps_the_path(self):
        child = Album.objects.get(pk=self.child.pk)
        child.description = 'Edited'
        child.save()
        self.assertEqual(Album.objects.get(pk=self.child.pk).path, self.child.path)

    def test_a_sub_album_written_without_its_path_is_refused(self):
        with self.assertRaises(IntegrityError):
            Album.objects.bulk_create([Album(name='Raw', album_id='raw00001', category='algorithm', project=self.project, parent=self.root)])

    def test_a_root_album_with_a_path_is_refused(self):
        with self.assertRaises(IntegrityError):
            Album.objects.filter(pk=self.other_root.pk).update(path='0000000001.')

    def test_depth_is_bounded(self):
        Album.objects.filter(pk=self.grandchild.pk).update(path='0000000001.' * MAX_DEPTH)
        deepest = Album.objects.get(pk=self.grandchild.pk)
        album = Album(name='Too deep', category='human', project=self.project, parent=deepest)
        with translation.override('en'), self.assertRaisesMessage(ValidationError, f'more than {MAX_DEPTH} levels'):
            album.full_clean()
        with self.assertRaises(ValueError):
            album.save()


class TestAlbumPathMigration(TransactionTestCase):
    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        self.migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())

    def test_existing_albums_get_their_path(self):
        apps = self.migrate([('albums', '0011_activity_dates')])
        project = apps.get_model('albums', 'Project').objects.create(name='Project')
        HistoricalAlbum = apps.get_model('albums', 'Album')
        root = HistoricalAlbum.objects.create(name='Root', category='acquisition', project=project, album_id='mig00101')
        child = HistoricalAlbum.objects.create(name='Child', category='algorithm', project=project, album_id='mig00102', parent=root)
        grandchild = HistoricalAlbum.objects.create(name='Grandchild', category='human', project=project, album_id='mig00103', parent=child)

        apps = self.migrate([('albums', '0012_album_path')])

        paths = dict(apps.get_model('albums', 'Album').objects.values_list('pk', 'path'))
        self.assertEqual(paths[root.pk], '')
        self.assertEqual(paths[child.pk], f'{root.pk:010d}.')
        self.assertEqual(paths[grandchild.pk], f'{root.pk:010d}.{child.pk:010d}.')
