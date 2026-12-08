"""SEC-3 (#83): the series download only serves series of the album named in the URL."""

import io
import zipfile
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project
from apps.core.models import Series, Study

User = get_user_model()

STREAM_ARCHIVE = 'apps.core.services.orthanc.stream_archive'


async def _fake_stream_archive(series_orthanc_ids):
    """Stands in for orthanc.stream_archive: a ZIP holding one entry per series, recognisable by its id, sent in small chunks."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for orthanc_id in series_orthanc_ids:
            archive.writestr(f'{orthanc_id}.dcm', f'archive of {orthanc_id}')
    content = buffer.getvalue()
    for start in range(0, len(content), 100):
        yield content[start : start + 100]


class TestDownloadSeries(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Download Project')
        cls.album = Album.objects.create(name='Album', category='acquisition', project=project)
        other_album = Album.objects.create(name='Other Album', category='acquisition', project=project)

        study = Study.objects.create(orthanc_id='study-1', uid='1.2.3')
        cls.series_a = Series.objects.create(orthanc_id='series-a', uid='1.2.3.1', modality='CT', study=study)
        cls.series_b = Series.objects.create(orthanc_id='series-b', uid='1.2.3.2', modality='CT', study=study)
        cls.foreign_series = Series.objects.create(orthanc_id='series-foreign', uid='1.2.3.9', modality='MR', study=study)
        cls.album.series.add(cls.series_a, cls.series_b)
        other_album.series.add(cls.foreign_series)

        cls.downloader = User.objects.create_user(username='downloader', password='x')
        cls.uploader = User.objects.create_user(username='uploader', password='x')
        cls.outsider = User.objects.create_user(username='outsider', password='x')
        AlbumMembership.objects.create(album=cls.album, user=cls.downloader, can_download=True)
        AlbumMembership.objects.create(album=cls.album, user=cls.uploader, can_upload=True)

    def setUp(self):
        # A server error must fail the assertions instead of being raised into the test.
        self.client = Client(raise_request_exception=False)
        self.url = reverse('download_series', kwargs={'album_id': self.album.album_id})
        patcher = patch(STREAM_ARCHIVE, side_effect=_fake_stream_archive)
        self.stream_archive = patcher.start()
        self.addCleanup(patcher.stop)

    def _download(self, *orthanc_ids):
        # The download button posts the selection as a single comma-separated value.
        return self.client.post(self.url, {'selected_series_orthanc_ids': ','.join(orthanc_ids)})

    @staticmethod
    async def _archive_entries(response) -> dict[str, bytes]:
        """The archive is streamed asynchronously: it is drained in the event loop that started it, as ASGI does."""
        content = b''.join([chunk async for chunk in response.streaming_content])
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            return {name: archive.read(name) for name in archive.namelist()}

    def _assert_nothing_requested_from_orthanc(self):
        self.stream_archive.assert_not_called()

    # Access to the album is checked first.

    def test_anonymous_is_redirected_to_login(self):
        response = self._download(self.series_a.orthanc_id)

        self.assertRedirects(response, f'{reverse("account_login")}?{urlencode({"next": self.url})}', fetch_redirect_response=False)
        self._assert_nothing_requested_from_orthanc()

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)

        response = self._download(self.series_a.orthanc_id)

        self.assertEqual(response.status_code, 404)
        self._assert_nothing_requested_from_orthanc()

    def test_member_without_can_download_gets_403(self):
        self.client.force_login(self.uploader)

        response = self._download(self.series_a.orthanc_id)

        self.assertEqual(response.status_code, 403)
        self._assert_nothing_requested_from_orthanc()

    # Series of the album are downloaded.

    async def test_downloads_the_selected_series_of_the_album(self):
        await self.async_client.aforce_login(self.downloader)

        response = await self.async_client.post(self.url, {'selected_series_orthanc_ids': f'{self.series_a.orthanc_id},{self.series_b.orthanc_id}'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        self.assertTrue(response['Content-Disposition'].startswith('attachment; filename="Album_selected_series_'))
        self.assertEqual(
            await self._archive_entries(response),
            {
                'series-a.dcm': b'archive of series-a',
                'series-b.dcm': b'archive of series-b',
            },
        )
        self.stream_archive.assert_called_once_with(['series-a', 'series-b'])

    async def test_the_database_connection_is_given_back_before_the_archive_is_relayed(self):
        """The archive can take minutes to relay: a pooled connection must not stay held meanwhile."""
        await self.async_client.aforce_login(self.downloader)
        events = []

        with patch('apps.albums.views.albums.download.release_db_connection', AsyncMock(side_effect=lambda: events.append('release'))):
            response = await self.async_client.post(self.url, {'selected_series_orthanc_ids': self.series_a.orthanc_id})
            async for _ in response.streaming_content:
                events.append('chunk')

        self.assertEqual(events[:2], ['release', 'chunk'])
        self.assertEqual(events.count('release'), 1)

    # Anything that is not a series of the album rejects the whole request before Orthanc is called.

    def test_series_of_another_album_is_rejected(self):
        self.client.force_login(self.downloader)

        response = self._download(self.foreign_series.orthanc_id)

        self.assertEqual(response.status_code, 404)
        self._assert_nothing_requested_from_orthanc()

    def test_mixing_album_and_foreign_series_is_rejected_as_a_whole(self):
        self.client.force_login(self.downloader)

        response = self._download(self.series_a.orthanc_id, self.foreign_series.orthanc_id)

        self.assertEqual(response.status_code, 404)
        self._assert_nothing_requested_from_orthanc()

    def test_unknown_series_id_is_rejected(self):
        self.client.force_login(self.downloader)

        response = self._download('not-a-series-of-the-platform')

        self.assertEqual(response.status_code, 404)
        self._assert_nothing_requested_from_orthanc()

    def test_empty_selection_is_rejected(self):
        self.client.force_login(self.downloader)

        response = self._download()

        self.assertEqual(response.status_code, 400)
        self._assert_nothing_requested_from_orthanc()

    def test_get_is_not_allowed(self):
        self.client.force_login(self.downloader)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 405)
