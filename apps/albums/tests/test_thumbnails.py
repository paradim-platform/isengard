"""PERF-06: series thumbnails by signed URLs, checked without any query, kept on disk, sent by nginx, pregenerated."""

import asyncio
import os
import shutil
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services import thumbnails
from apps.core.models import Series, Study
from apps.core.services.orthanc import OrthancUnavailable

RENDER = 'apps.core.services.orthanc.render_thumbnail'
STATISTICS = 'apps.core.services.orthanc.series_statistics'
JPEG = b'\xff\xd8\xffJPEG'

User = get_user_model()


class ThumbnailTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='viewer', password='x')
        project = Project.objects.create(name='Thumbnails')
        ProjectMembership.objects.create(project=project, user=cls.user)
        cls.album = Album.objects.create(name='Album', category='acquisition', project=project)
        AlbumMembership.objects.create(album=cls.album, user=cls.user)
        cls.study = Study.objects.create(orthanc_id='thumb-study', uid='8.1')
        cls.ct = Series.objects.create(orthanc_id='thumb-ct', uid='8.1.1', modality='CT', study=cls.study)
        cls.seg = Series.objects.create(orthanc_id='thumb-seg', uid='8.1.2', modality='SEG', study=cls.study)
        cls.album.series.add(cls.ct, cls.seg)

    def setUp(self):
        directory = Path(tempfile.mkdtemp(prefix='thumbnails-test-'))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        self.enterContext(override_settings(THUMBNAILS={**settings.THUMBNAILS, 'DIR': directory}))
        self.directory = directory
        self.client.force_login(self.user)
        self.enterContext(patch(STATISTICS, new_callable=AsyncMock, return_value={'CountInstances': 1}))

    def urls(self, client=None) -> dict[str, str]:
        response = (client or self.client).get(reverse('study_series', args=[self.album.album_id, self.study.orthanc_id]))
        return {s.orthanc_id: s.thumbnail_url for s in response.context['series']}


class TestSignedUrls(ThumbnailTestCase):
    def test_the_url_names_the_series_and_its_version_and_no_patient_data(self):
        url = self.urls()[self.ct.orthanc_id]
        self.assertTrue(url.startswith(f'/thumbnails/{self.ct.orthanc_id}/{thumbnails.version(self.ct)}.jpg?e='))
        self.assertIn('&s=', url)

    def test_a_modality_without_a_preview_is_a_static_image(self):
        url = self.urls()[self.seg.orthanc_id]
        self.assertTrue(url.startswith('/static/images/series/dicom_seg_image'))

    def test_every_static_image_exists(self):
        static_dir = Path(settings.BASE_DIR) / 'apps/core/static'
        for name in (*thumbnails.GENERIC_IMAGES.values(), thumbnails.FALLBACK_IMAGE):
            with self.subTest(name):
                self.assertTrue((static_dir / name).read_bytes().startswith(b'\x89PNG'))

    def test_served_without_any_query(self):
        url = self.urls()[self.ct.orthanc_id]
        with patch(RENDER, new_callable=AsyncMock, return_value=JPEG):
            self.client.get(url)  # rendered and written
            with self.assertNumQueries(0):
                response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, JPEG)

    def test_refused_when_forged_expired_or_from_another_session(self):
        url = self.urls()[self.ct.orthanc_id]
        path, query = url.split('?')
        params = dict(pair.split('=') for pair in query.split('&'))
        # The last hex digit changed, never to itself: a signature ending in 0 (one in 16) stayed valid with a 0 put there.
        signature = params['s']
        forged = f'{path}?e={params["e"]}&s={signature[:-1]}{"1" if signature[-1] == "0" else "0"}'
        longer = f'{path}?e={int(params["e"]) + 1800}&s={params["s"]}'
        other_version = f'/thumbnails/{self.ct.orthanc_id}/1.jpg?{query}'
        other_series = f'/thumbnails/{self.seg.orthanc_id}/{thumbnails.version(self.seg)}.jpg?{query}'
        with patch(RENDER, new_callable=AsyncMock, return_value=JPEG) as render:
            for refused in (forged, longer, other_version, other_series, path):
                with self.subTest(refused):
                    self.assertEqual(self.client.get(refused).status_code, 403)
            # Another session of the same user, and no session at all.
            other_client = Client()
            other_client.force_login(self.user)
            self.assertEqual(other_client.get(url).status_code, 403)
            self.assertEqual(Client().get(url).status_code, 403)
        render.assert_not_awaited()

    def test_an_expired_url_is_refused(self):
        with patch('apps.albums.services.thumbnails.time.time', return_value=time.time() - 3 * 3600):
            url = self.urls()[self.ct.orthanc_id]
        with patch(RENDER, new_callable=AsyncMock, return_value=JPEG):
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_expiry_is_an_hour_at_least_rounded_to_the_half_hour(self):
        now = 1_700_000_100
        self.assertEqual(thumbnails.expiry(now) % thumbnails.EXPIRY_STEP, 0)
        self.assertGreaterEqual(thumbnails.expiry(now) - now, 3600)
        self.assertLess(thumbnails.expiry(now) - now, 3600 + thumbnails.EXPIRY_STEP)
        # The same URL for the whole half-hour: the browser keeps the image across reloads.
        self.assertEqual(thumbnails.expiry(now), thumbnails.expiry(now + 60))

    def test_a_new_instance_changes_the_url(self):
        before = self.urls()[self.ct.orthanc_id]
        Series.objects.filter(pk=self.ct.pk).update(last_instance_at=timezone.now() + timedelta(seconds=5))
        self.assertNotEqual(self.urls()[self.ct.orthanc_id].split('?')[0], before.split('?')[0])


class TestServing(ThumbnailTestCase):
    def test_rendered_once_then_read_from_disk(self):
        url = self.urls()[self.ct.orthanc_id]
        with patch(RENDER, new_callable=AsyncMock, return_value=JPEG) as render:
            first = self.client.get(url)
            second = self.client.get(url)
        render.assert_awaited_once_with(self.ct.orthanc_id)
        self.assertEqual((first.content, second.content), (JPEG, JPEG))
        self.assertEqual(first['Content-Type'], 'image/jpeg')
        self.assertTrue((self.directory / f'{self.ct.orthanc_id}-{thumbnails.version(self.ct)}.jpg').exists())

    def test_cache_headers(self):
        url = self.urls()[self.ct.orthanc_id]
        with patch(RENDER, new_callable=AsyncMock, return_value=JPEG):
            response = self.client.get(url)
            not_modified = self.client.get(url, headers={'If-None-Match': response['ETag']})
        cache_control = response['Cache-Control']
        self.assertIn('private', cache_control)
        self.assertIn('immutable', cache_control)
        max_age = int(cache_control.split('max-age=')[1].split(',')[0])
        self.assertTrue(3500 < max_age <= 3600 + thumbnails.EXPIRY_STEP)
        self.assertEqual(not_modified.status_code, 304)

    @override_settings()
    def test_via_nginx(self):
        settings.THUMBNAILS = {**settings.THUMBNAILS, 'VIA_NGINX': True}
        url = self.urls()[self.ct.orthanc_id]
        with patch(RENDER, new_callable=AsyncMock, return_value=JPEG):
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['X-Accel-Redirect'], f'/_thumbnails/{self.ct.orthanc_id}-{thumbnails.version(self.ct)}.jpg')
        self.assertEqual(response.content, b'')
        self.assertIn('immutable', response['Cache-Control'])

    def test_nothing_to_preview_redirects_to_the_generic_image(self):
        url = self.urls()[self.ct.orthanc_id]
        with patch(RENDER, new_callable=AsyncMock, return_value=None):
            response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/static/images/series/dicom_generique_image', response['Location'])
        self.assertEqual(list(self.directory.glob('*.jpg')), [])

    def test_an_orthanc_outage_answers_503_for_the_image_only(self):
        url = self.urls()[self.ct.orthanc_id]
        with patch(RENDER, new_callable=AsyncMock, side_effect=OrthancUnavailable('down')):
            self.assertEqual(self.client.get(url).status_code, 503)

    def test_a_file_on_disk_answers_during_an_outage(self):
        url = self.urls()[self.ct.orthanc_id]
        with patch(RENDER, new_callable=AsyncMock, return_value=JPEG):
            self.client.get(url)
        with patch(RENDER, new_callable=AsyncMock, side_effect=OrthancUnavailable('down')):
            self.assertEqual(self.client.get(url).content, JPEG)


class TestFiles(TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp(prefix='thumbnails-files-'))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.enterContext(override_settings(THUMBNAILS={**settings.THUMBNAILS, 'DIR': self.directory, 'MAX_FILES': 10}))

    def test_a_new_version_replaces_the_older_one(self):
        with patch(RENDER, new_callable=AsyncMock, return_value=JPEG):
            async_to_sync(thumbnails.ensure)('abc', 1)
            async_to_sync(thumbnails.ensure)('abc-def', 1)  # another series whose ID starts like it
            async_to_sync(thumbnails.ensure)('abc', 2)
        self.assertEqual(sorted(path.name for path in self.directory.iterdir()), ['abc-2.jpg', 'abc-def-1.jpg'])

    def test_written_atomically(self):
        with patch(RENDER, new_callable=AsyncMock, return_value=JPEG):
            async_to_sync(thumbnails.ensure)('abc', 1)
        self.assertEqual([path.name for path in self.directory.iterdir()], ['abc-1.jpg'])  # no temporary file left

    def test_prune_keeps_the_newest(self):
        for index in range(15):
            path = self.directory / f's{index}-1.jpg'
            path.write_bytes(JPEG)
            os.utime(path, (1_000_000 + index, 1_000_000 + index))
        self.assertEqual(thumbnails.prune(self.directory), 6)
        self.assertEqual(sorted(path.name for path in self.directory.iterdir()), sorted(f's{index}-1.jpg' for index in range(6, 15)))
        self.assertEqual(thumbnails.prune(self.directory), 0)


class TestPregeneration(ThumbnailTestCase):
    def setUp(self):
        super().setUp()
        # Off for the other tests (config/settings/dev.py): on here.
        self.enterContext(override_settings(THUMBNAILS={**settings.THUMBNAILS, 'PREGENERATE': True}))

    async def pregenerate(self, orthanc_ids):
        await thumbnails.schedule_pregeneration(orthanc_ids)
        await asyncio.gather(*thumbnails._TASKS)

    def test_renders_the_missing_thumbnails_and_skips_the_others(self):
        other = Series.objects.create(orthanc_id='thumb-ct2', uid='8.1.3', modality='MR', study=self.study)
        (self.directory / f'{other.orthanc_id}-{thumbnails.version(other)}.jpg').write_bytes(JPEG)
        with patch(RENDER, new_callable=AsyncMock, return_value=JPEG) as render:
            async_to_sync(self.pregenerate)([self.ct.orthanc_id, self.seg.orthanc_id, other.orthanc_id, 'unknown'])
        # The SEG has a static image; the MR is already on disk; an unknown series is not in Isengard.
        render.assert_awaited_once_with(self.ct.orthanc_id)
        self.assertTrue((self.directory / f'{self.ct.orthanc_id}-{thumbnails.version(self.ct)}.jpg').exists())

    def test_bounded(self):
        series = [Series.objects.create(orthanc_id=f'bulk-{index}', uid=f'8.2.{index}', modality='CT', study=self.study) for index in range(10)]
        in_flight = peak = 0

        async def render(orthanc_id):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return JPEG

        with patch(RENDER, new=render):
            async_to_sync(self.pregenerate)([s.orthanc_id for s in series])
        self.assertEqual(peak, thumbnails.PREGENERATION_CONCURRENCY)
        self.assertEqual(len(list(self.directory.glob('bulk-*.jpg'))), 10)

    def test_failures_are_logged_never_raised(self):
        with patch(RENDER, new_callable=AsyncMock, side_effect=OrthancUnavailable('down')), self.assertLogs('apps.albums.services.thumbnails', 'WARNING'):
            async_to_sync(self.pregenerate)([self.ct.orthanc_id])
        self.assertEqual(list(self.directory.glob('*.jpg')), [])

    def test_nothing_to_do(self):
        with patch(RENDER, new_callable=AsyncMock) as render:
            async_to_sync(self.pregenerate)([])
            async_to_sync(self.pregenerate)([self.seg.orthanc_id])
        render.assert_not_awaited()
        self.assertFalse(thumbnails._TASKS)


class TestPregenerationAfterAnUpload(TestCase):
    """The series an upload or a STOW-RS request stored get their thumbnails rendered in advance."""

    def test_each_batch_schedules_the_series_it_stored(self):
        import uuid
        from unittest.mock import AsyncMock, patch

        from django.contrib.auth import get_user_model
        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.albums.models import Album, AlbumMembership, Project
        from apps.albums.tests.test_upload_batches import _store
        from apps.core.tests.test_ingestion import STORE_IN_ORTHANC, _dicom_bytes

        user = get_user_model().objects.create_user('pregenerating-uploader')
        album = Album.objects.create(name='Pregenerated', category='acquisition', project=Project.objects.create(name='Pregeneration'))
        AlbumMembership.objects.create(album=album, user=user, can_upload=True)
        self.client.force_login(user)
        files = [SimpleUploadedFile(f'{n}.dcm', _dicom_bytes('4.4', f'4.4.{n % 2}', f'4.4.{n % 2}.{n}')) for n in range(4)]
        with patch(STORE_IN_ORTHANC, side_effect=_store), patch('apps.albums.services.thumbnails.schedule_pregeneration', new_callable=AsyncMock) as schedule:
            self.client.post(
                f'{reverse("upload_dicom", args=[album.album_id])}?source=file',
                {'file-dicom-input': files},
                headers={'X-Upload-ID': str(uuid.uuid4()), 'X-Upload-Batch': '1/1'},
            )
        self.assertEqual(set(schedule.await_args.args[0]), {'series-4.4.0', 'series-4.4.1'})
