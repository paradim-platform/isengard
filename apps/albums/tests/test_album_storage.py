"""The storage of an album in Orthanc (size and instances), loaded by the album page when the user asks for it."""

from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services.album_storage import AlbumStorage, album_storage
from apps.core.models import Series, Study
from apps.core.services.orthanc import OrthancNotFound

STATISTICS = 'apps.core.services.orthanc.series_statistics'

SIZES = {
    'se-1': {'CountInstances': 100, 'DicomDiskSize': '1500000000', 'DiskSize': '1600000000'},
    'se-2': {'CountInstances': 2, 'DicomDiskSize': '500000000'},
    # An older Orthanc, without DicomDiskSize.
    'se-3': {'CountInstances': 1, 'DiskSize': '1000'},
}


async def statistics(orthanc_id):
    if orthanc_id not in SIZES:
        raise OrthancNotFound(orthanc_id)
    return SIZES[orthanc_id]


class AlbumStorageTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='user', password='x')
        project = Project.objects.create(name='Project')
        ProjectMembership.objects.create(project=project, user=cls.user)
        cls.album = Album.objects.create(name='Album', category='acquisition', project=project)
        AlbumMembership.objects.create(album=cls.album, user=cls.user)
        cls.hidden = Album.objects.create(name='Hidden', category='acquisition', project=project)
        study = Study.objects.create(orthanc_id='st', uid='1.1')
        cls.album.series.add(
            Series.objects.create(orthanc_id='se-1', uid='1.1.1', modality='CT', study=study),
            Series.objects.create(orthanc_id='se-2', uid='1.1.2', modality='SEG', study=study),
        )


@patch(STATISTICS, new=statistics)
class TestAlbumStorageService(AlbumStorageTestCase):
    def _storage(self, *orthanc_ids):
        return async_to_sync(album_storage)(Series.objects.filter(orthanc_id__in=orthanc_ids))

    def _add(self, orthanc_id):
        return Series.objects.create(orthanc_id=orthanc_id, uid=f'1.1.{orthanc_id}', modality='CT', study=Study.objects.get(uid='1.1'))

    def test_sums_the_dicom_files_and_instances(self):
        self._add('se-3')
        self.assertEqual(self._storage('se-1', 'se-2', 'se-3'), AlbumStorage(size=2000001000, instance_count=103, unavailable_count=0))

    def test_a_series_orthanc_cannot_describe_is_counted_apart_and_logged_once(self):
        self._add('missing')
        self._add('missing-too')
        with self.assertLogs('apps.core.services.counters', 'WARNING') as logs:
            storage = self._storage('se-1', 'missing', 'missing-too')

        self.assertEqual(storage, AlbumStorage(size=1500000000, instance_count=100, unavailable_count=2))
        self.assertEqual(len(logs.output), 1)
        self.assertIn('Orthanc could not describe 2 of 3 series', logs.output[0])

    def test_orthanc_is_asked_once_then_the_counters_are_summed_in_sql(self):
        self._storage('se-2', 'se-1')

        with patch(STATISTICS, new=AsyncMock(side_effect=AssertionError('Orthanc asked again'))):
            storage = self._storage('se-1', 'se-2')
        self.assertEqual((storage.size, storage.instance_count), (2000000000, 102))
        self.assertIsNotNone(storage.checked_at)

    def test_a_series_orthanc_failed_to_describe_is_asked_again(self):
        self._add('missing')
        self._storage('missing')

        with patch(STATISTICS, new=AsyncMock(return_value={'CountInstances': 5, 'DicomDiskSize': '1'})):
            self.assertEqual(self._storage('missing').instance_count, 5)

    def test_counters_of_new_instances_add_to_checked_ones(self):
        from apps.core.services.counters import record_stored_instance

        self._storage('se-2')
        series = Series.objects.get(orthanc_id='se-2')
        async_to_sync(record_stored_instance)(series.pk, 1000)
        self.assertEqual(self._storage('se-2'), AlbumStorage(size=500001000, instance_count=3, unavailable_count=0, checked_at=Series.objects.get(pk=series.pk).counters_synced_at))

    def test_an_empty_album(self):
        self.assertEqual(self._storage(), AlbumStorage(size=0, instance_count=0, unavailable_count=0))


@patch(STATISTICS, new=statistics)
class TestAlbumStorageView(AlbumStorageTestCase):
    def setUp(self):
        self.client.force_login(self.user)

    def test_the_fragment_shows_the_size_and_instances(self):
        response = self.client.get(reverse('album_storage', args=[self.album.album_id]))

        self.assertTemplateUsed(response, 'partials/album_storage.html')
        self.assertContains(response, '1.9\xa0GB · 102 instances')
        self.assertEqual(response['Cache-Control'], 'private, no-store')

    def test_a_series_orthanc_cannot_describe_is_reported(self):
        self.album.series.add(Series.objects.create(orthanc_id='missing', uid='1.1.3', modality='SR', study=Study.objects.get(uid='1.1')))

        self.assertContains(self.client.get(reverse('album_storage', args=[self.album.album_id])), '(1 series unknown)')

    def test_checked_counters_tell_when_they_were_checked(self):
        self.client.get(reverse('album_storage', args=[self.album.album_id]))  # asks Orthanc, saves the counters as checked

        response = self.client.get(reverse('album_storage', args=[self.album.album_id]))
        self.assertContains(response, 'title="As known to Isengard, checked against Orthanc on ')

    def test_an_album_the_user_does_not_see_answers_404(self):
        self.assertEqual(self.client.get(reverse('album_storage', args=[self.hidden.album_id])).status_code, 404)

    def test_the_album_page_loads_it_only_on_demand(self):
        response = self.client.get(reverse('album_studies', args=[self.album.album_id]))

        self.assertContains(response, f'<button type="button" hx-get="{reverse("album_storage", args=[self.album.album_id])}"')
        self.assertNotContains(response, 'hx-trigger="load"')

    def test_translated(self):
        response = self.client.get(reverse('album_storage', args=[self.album.album_id]), HTTP_ACCEPT_LANGUAGE='fr')

        self.assertContains(response, '102 instances')
        self.assertContains(response, '1,9\xa0Gio')
