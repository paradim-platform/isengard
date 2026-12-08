"""DB-03: the counters of a series' instances and the dates of the last change of an album and of its project, kept by
every write path (apps.core.services.counters, apps.albums.services.activity)."""

import io
from datetime import timedelta
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, Project
from apps.albums.services import activity
from apps.albums.services.freeze import freeze_album
from apps.albums.services.project_filters import filtered_projects
from apps.albums.services.removal import delete_album, remove_series
from apps.albums.services.sorting import Sort
from apps.core.models import Series, Study
from apps.core.services.ingestion import ingest_instance
from apps.core.tests.test_ingestion import STORE_IN_ORTHANC, _dicom_bytes, _stored

User = get_user_model()


class ActivityTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='activity-steward')
        cls.project = Project.objects.create(name='Activity')
        cls.project.stewards.add(cls.steward)
        cls.album = Album.objects.create(name='Album', category=Album.Category.ACQUISITION, project=cls.project)
        cls.other = Album.objects.create(name='Other', category=Album.Category.ACQUISITION, project=cls.project)
        cls.study = Study.objects.create(orthanc_id='act-st', uid='3.1')
        cls.series = Series.objects.create(orthanc_id='act-se', uid='3.1.1', modality='CT', study=cls.study)
        cls.album.series.add(cls.series)

    def _dates(self, album=None):
        album = Album.objects.get(pk=(album or self.album).pk)
        project = Project.objects.get(pk=self.project.pk)
        return album.last_ingestion_at, project.last_activity_at

    def _ingest(self, series_uid, series_orthanc_id, status='Success', sop_uid=None):
        data = _dicom_bytes(self.study.uid, series_uid, sop_uid or f'{series_uid}.1')
        with patch(STORE_IN_ORTHANC, return_value={**_stored(self.study.orthanc_id, series_orthanc_id), 'Status': status}):
            result = async_to_sync(ingest_instance)(io.BytesIO(data), album=self.album, actor=self.steward)
        self.assertTrue(result.ok, result.message)
        return len(data)


class TestTouchAlbum(ActivityTestCase):
    def test_dates_the_album_and_its_project_but_not_their_settings(self):
        updated_at = Album.objects.get(pk=self.album.pk).updated_at
        async_to_sync(activity.touch_album)(self.album)

        album_date, project_date = self._dates()
        self.assertIsNotNone(album_date)
        self.assertEqual(album_date, project_date)
        self.assertEqual(Album.objects.get(pk=self.album.pk).updated_at, updated_at)
        self.assertEqual(Album.objects.get(pk=self.album.pk).last_update, album_date)

    def test_written_once_a_minute_at_most(self):
        recent = timezone.now() - timedelta(seconds=20)
        Album.objects.filter(pk=self.album.pk).update(last_ingestion_at=recent)
        async_to_sync(activity.touch_album)(self.album)
        self.assertEqual(self._dates()[0], recent)

        stale = timezone.now() - timedelta(minutes=5)
        Album.objects.filter(pk=self.album.pk).update(last_ingestion_at=stale)
        async_to_sync(activity.touch_album)(self.album)
        self.assertGreater(self._dates()[0], stale)


class TestIngestionCounters(ActivityTestCase):
    def test_a_new_instance_is_counted_and_dates_the_album(self):
        size = self._ingest(self.series.uid, self.series.orthanc_id)

        series = Series.objects.get(pk=self.series.pk)
        self.assertEqual((series.instance_count, series.size_bytes), (1, size))
        self.assertIsNotNone(series.last_instance_at)
        self.assertIsNone(series.counters_synced_at)  # counted by Isengard, not checked against Orthanc
        self.assertIsNotNone(self._dates()[0])

    def test_a_new_series_starts_at_its_first_instance(self):
        size = self._ingest('3.1.2', 'act-new')
        self.assertEqual(Series.objects.filter(orthanc_id='act-new').values_list('instance_count', 'size_bytes').get(), (1, size))

    def test_an_instance_orthanc_already_had_is_not_counted_and_changes_nothing(self):
        self._ingest(self.series.uid, self.series.orthanc_id, status='AlreadyStored')

        series = Series.objects.get(pk=self.series.pk)
        self.assertEqual((series.instance_count, series.size_bytes), (0, 0))
        self.assertEqual(self._dates(), (None, None))

    def test_instances_add_up(self):
        sizes = [self._ingest(self.series.uid, self.series.orthanc_id, sop_uid=f'3.1.1.{n}') for n in range(3)]
        self.assertEqual(Series.objects.filter(pk=self.series.pk).values_list('instance_count', 'size_bytes').get(), (3, sum(sizes)))


class TestWritePathsDateTheAlbum(ActivityTestCase):
    def test_removal(self):
        async_to_sync(remove_series)(self.album, [self.series])
        self.assertIsNotNone(self._dates()[0])

    def test_copy(self):
        self.client.force_login(self.steward)
        url = reverse('copy_data_to_album', kwargs={'album_id': self.album.album_id})
        response = self.client.post(url, {'album_transfer': self.other.album_id, 'selected_series': self.series.uid})
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(self._dates(self.other)[0])
        self.assertIsNone(self._dates()[0])  # the source is not changed

    def test_freeze_dates_the_snapshot(self):
        snapshot = async_to_sync(freeze_album)(self.steward, self.album, name='Snapshot', members=[])
        self.assertIsNotNone(self._dates(snapshot)[0])

    def test_album_deletion_dates_the_project(self):
        async_to_sync(delete_album)(self.other)
        self.assertIsNotNone(self._dates()[1])


class TestLastUpdateSorts(ActivityTestCase):
    def test_projects_sort_on_their_last_activity(self):
        quiet = Project.objects.create(name='Quiet')
        quiet.stewards.add(self.steward)
        Project.objects.filter(pk=quiet.pk).update(updated_at=timezone.now() + timedelta(hours=1))
        async_to_sync(activity.touch_album)(self.album)
        Project.objects.filter(pk=self.project.pk).update(last_activity_at=timezone.now() + timedelta(hours=2))

        ordered = list(filtered_projects(user=self.steward, sort=Sort(key='updated', descending=True)).values_list('name', flat=True))
        self.assertEqual(ordered[:2], ['Activity', 'Quiet'])

    def test_the_album_row_shows_the_last_change_of_its_series(self):
        Album.objects.filter(pk=self.album.pk).update(last_ingestion_at=timezone.now() + timedelta(days=400))
        self.client.force_login(self.steward)
        albums = {album.pk: album for album in self.client.get(reverse('list_project_albums', kwargs={'project_id': self.project.pk})).context['albums']}
        self.assertEqual(albums[self.album.pk].last_update, Album.objects.get(pk=self.album.pk).last_ingestion_at)
