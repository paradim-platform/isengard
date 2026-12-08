"""FEAT-01 and PERF-11: the web upload in batches, a few instances in flight at once. Orthanc is a stub of POST /instances:
each instance gets the series Orthanc ID of its SeriesInstanceUID."""

import asyncio
import io
import uuid
import zipfile
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.albums.models import Album, AlbumMembership, Project, UploadJob
from apps.core.models import Series
from apps.core.services import orthanc
from apps.core.services.ingestion import ingest_each
from apps.core.tests.test_ingestion import STORE_IN_ORTHANC, _dicom_bytes

User = get_user_model()
STUDY_UID = '9.8.7'


def _stored_for(dicom) -> dict:
    """Orthanc's answer to POST /instances for ``dicom``: the series of its SeriesInstanceUID."""
    import pydicom

    dicom.seek(0)
    dataset = pydicom.dcmread(dicom, stop_before_pixels=True)
    dicom.seek(0)
    return {
        'ID': f'instance-{dataset.SOPInstanceUID}',
        'ParentPatient': 'patient',
        'ParentStudy': 'study-orthanc',
        'ParentSeries': f'series-{dataset.SeriesInstanceUID}',
        'Status': 'Success',
    }


async def _store(dicom):
    return _stored_for(dicom)


def _file(series_uid: str, number: int) -> SimpleUploadedFile:
    return SimpleUploadedFile(f'{series_uid}-{number}.dcm', _dicom_bytes(STUDY_UID, series_uid, f'{series_uid}.{number}'))


class UploadTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Batches')
        cls.album = Album.objects.create(name='Batches album', category='acquisition', project=project)
        cls.uploader = User.objects.create_user('batch-uploader')
        cls.other = User.objects.create_user('other-uploader')
        for user in (cls.uploader, cls.other):
            AlbumMembership.objects.create(album=cls.album, user=user, can_upload=True)

    def setUp(self):
        self.client.force_login(self.uploader)
        self.upload_id = str(uuid.uuid4())
        patcher = patch(STORE_IN_ORTHANC, side_effect=_store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def batch(self, files, index=1, count=2, upload_id=None, client=None):
        return (client or self.client).post(
            f'{reverse("upload_dicom", args=[self.album.album_id])}?source=file',
            {'file-dicom-input': files},
            headers={'X-Upload-ID': upload_id or self.upload_id, 'X-Upload-Batch': f'{index}/{count}'},
        )

    def finish(self, upload_id=None):
        return self.client.post(reverse('upload_finish', args=[self.album.album_id, upload_id or self.upload_id]))

    def cancel(self):
        return self.client.post(reverse('cancel_upload', args=[self.album.album_id]), headers={'X-Upload-ID': self.upload_id})


class TestBatches(UploadTestCase):
    def test_batches_add_up_and_the_report_closes_the_upload(self):
        first = self.batch([_file('1.1', 1), _file('1.1', 2)], 1)
        second = self.batch([_file('1.2', 1), SimpleUploadedFile('broken.dcm', b'not dicom')], 2)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), {'success': 2, 'processed': 2, 'failures': []})
        self.assertEqual(second.json()['success'], 1)
        self.assertEqual([(f['name'], f['file']) for f in second.json()['failures']], [('broken.dcm', 1)])

        job = UploadJob.objects.get(upload_id=self.upload_id)
        self.assertEqual((job.total_files, job.processed_files, job.success_count, job.failed_count, job.batches_done, job.batches_total), (4, 4, 3, 1, 2, 2))
        progress = self.client.get(reverse('upload_progress', args=[self.album.album_id, self.upload_id])).json()
        self.assertEqual((progress['percent'], progress['failed']), (100, 1))

        report = self.finish()
        self.assertEqual(report.status_code, 200)
        self.assertTemplateUsed(report, 'partials/upload_results.html')
        self.assertContains(report, '3 / 4')
        self.assertContains(report, 'broken.dcm')
        self.assertFalse(UploadJob.objects.filter(upload_id=self.upload_id).exists())
        self.assertEqual(self.album.series.count(), 2)
        # Finishing again: nothing left to report.
        self.assertEqual(self.finish().status_code, 204)

    def test_zip_members_are_counted_and_ingested_one_by_one(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            for number in range(5):
                archive.writestr(f'member-{number}.dcm', _dicom_bytes(STUDY_UID, '2.1', f'2.1.{number}'))
            archive.writestr('folder/', '')
        response = self.batch([SimpleUploadedFile('archive.zip', buffer.getvalue())], 1, 1)
        self.assertEqual(response.json()['success'], 5)
        self.assertEqual(UploadJob.objects.get(upload_id=self.upload_id).total_files, 5)
        self.assertEqual(Series.objects.get(orthanc_id='series-2.1').instance_count, 5)

    def test_another_users_upload_is_refused(self):
        self.batch([_file('3.1', 1)], 1)
        self.client.force_login(self.other)
        self.assertEqual(self.batch([_file('3.1', 2)], 2).status_code, 403)
        self.assertEqual(self.client.post(reverse('cancel_upload', args=[self.album.album_id]), headers={'X-Upload-ID': self.upload_id}).status_code, 403)
        # The report of someone else's upload: none for this user.
        self.assertEqual(self.finish().status_code, 204)
        self.assertTrue(UploadJob.objects.filter(upload_id=self.upload_id).exists())

    def test_the_failures_kept_for_the_report_are_bounded(self):
        with patch.object(UploadJob, 'MAX_ERRORS', 3):
            self.batch([SimpleUploadedFile(f'broken-{n}.dcm', b'x') for n in range(5)], 1, 1)
        job = UploadJob.objects.get(upload_id=self.upload_id)
        self.assertEqual((job.failed_count, len(job.errors)), (5, 3))
        report = self.finish()
        self.assertContains(report, '0 / 5')


class TestCancel(UploadTestCase):
    def test_cancel_unlinks_what_the_previous_batches_linked(self):
        self.batch([_file('4.1', 1)], 1)
        self.assertEqual(self.album.series.count(), 1)

        self.assertEqual(self.cancel().status_code, 204)
        self.assertEqual(self.album.series.count(), 0)
        # Never in Orthanc: only the album's link and the orphan row go.
        self.assertFalse(Series.objects.filter(orthanc_id='series-4.1').exists())

        self.assertEqual(self.batch([_file('4.2', 1)], 2).status_code, 204)
        self.assertFalse(Series.objects.filter(orthanc_id='series-4.2').exists())
        self.assertEqual(self.finish().status_code, 204)
        self.assertFalse(UploadJob.objects.filter(upload_id=self.upload_id).exists())

    def test_a_series_held_before_the_upload_stays(self):
        self.batch([_file('5.1', 1)], 1, 1)
        self.finish()
        self.upload_id = str(uuid.uuid4())
        self.batch([_file('5.1', 2), _file('5.2', 1)], 1, 1)
        self.cancel()
        self.assertEqual(list(self.album.series.values_list('orthanc_id', flat=True)), ['series-5.1'])


class TestPendingUploads(UploadTestCase):
    def test_the_album_page_offers_to_keep_or_cancel_an_upload_it_does_not_drive(self):
        self.batch([_file('6.1', 1)], 1, 3)
        page = self.client.get(reverse('album_studies', args=[self.album.album_id]))
        self.assertContains(page, f'data-pending-upload="{self.upload_id}"', count=2)
        self.assertContains(page, '1 of 1 files processed')

    def test_the_page_carries_the_upload_client_and_its_configuration(self):
        page = self.client.get(reverse('album_studies', args=[self.album.album_id]))
        config = page.context['upload_config']
        self.assertEqual((config['batching'], config['batchFiles'], config['parallel']), (True, 64, 3))
        self.assertContains(page, 'id="upload-config"')
        self.assertContains(page, '/static/albums/upload.js')
        # The inputs no longer post themselves through htmx: upload.js sends their files in batches.
        self.assertNotContains(page, 'upload-dicom/?source=')

    @override_settings(UPLOAD_BATCHING=False)
    def test_without_batching_one_request_for_every_file(self):
        config = self.client.get(reverse('album_studies', args=[self.album.album_id])).context['upload_config']
        self.assertEqual((config['batching'], config['parallel']), (False, 1))


class TestIngestEach(SimpleTestCase):
    def test_at_most_the_concurrency_in_flight_and_every_item_ingested(self):
        in_flight = peak = 0
        done = []

        async def ingest(item):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            done.append(item)

        async def items():
            for number in range(20):
                yield number

        async_to_sync(ingest_each)(items(), ingest, concurrency=4)
        self.assertEqual(peak, 4)
        self.assertEqual(sorted(done), list(range(20)))

    def test_the_next_item_waits_for_a_free_slot(self):
        produced = []

        async def ingest(item):
            await asyncio.sleep(0.01)

        async def items():
            for number in range(6):
                produced.append(number)
                # Never more than 2 items alive: the producer only runs when a slot is free.
                yield number

        async def run():
            task = asyncio.ensure_future(ingest_each(items(), ingest, concurrency=2))
            await asyncio.sleep(0.005)
            alive = len(produced)
            await task
            return alive

        self.assertEqual(async_to_sync(run)(), 2)

    def test_an_outage_is_raised_as_itself_and_stops_the_rest(self):
        started = []

        async def ingest(item):
            started.append(item)
            if item == 2:
                raise orthanc.OrthancUnavailable('down')
            await asyncio.sleep(0.05)

        async def items():
            for number in range(50):
                yield number

        with self.assertRaises(orthanc.OrthancUnavailable):
            async_to_sync(ingest_each)(items(), ingest, concurrency=3)
        self.assertLess(len(started), 10)
