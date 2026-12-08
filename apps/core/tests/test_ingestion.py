"""ARCH-2 (#107): the web upload and STOW-RS ingest every instance through apps.core.services.ingestion.

Orthanc is replaced by a mock of POST /instances (and DELETE /instances/{id}): there is no Orthanc server in the test
environment, and Orthanc's answer is what decides which Study and Series rows the instance belongs to.
"""

import asyncio
import hashlib
import io
import json
import uuid
from datetime import date, time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pydicom
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from pydicom import config
from pydicom.dataelem import DataElement
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from apps.albums.models import Album, Project, Token
from apps.core.models import Series, Study
from apps.core.services.dicom_tags import MissingTag, read_text, read_time, required_uid
from apps.core.services.ingestion import FailureReason, _read_headers, ingest_instance

User = get_user_model()

STORE_IN_ORTHANC = 'apps.core.services.ingestion.store_instance'
DELETE_FROM_ORTHANC = 'apps.core.services.ingestion.delete_orthanc_instance'

WRITE_TOKEN = 'test-ingestion-write'
BOUNDARY = 'INGESTBOUNDARY'
PATIENT_NAME = 'Secret^Patient'
SOP_CLASS_UID = '1.2.840.10008.5.1.4.1.1.7'


def _dicom_bytes(study_uid: str, series_uid: str, sop_uid: str, patient_id: str = 'PAT-1', **tags) -> bytes:
    ds = Dataset()
    ds.PatientID = patient_id
    ds.PatientName = PATIENT_NAME
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = series_uid
    ds.SOPInstanceUID = sop_uid
    ds.SOPClassUID = SOP_CLASS_UID
    ds.StudyDate = '20260101'
    ds.StudyDescription = 'Study'
    ds.SeriesDescription = 'Series'
    ds.AccessionNumber = 'ACC-1'
    ds.Modality = 'CT'
    with config.disable_value_validation():  # the tests send malformed values on purpose
        for keyword, value in tags.items():
            if value is None:
                delattr(ds, keyword)
            else:
                setattr(ds, keyword, value)
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = SOP_CLASS_UID
    ds.file_meta.MediaStorageSOPInstanceUID = sop_uid
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    buffer = io.BytesIO()
    ds.save_as(buffer, enforce_file_format=True)
    return buffer.getvalue()


def _stored(study_orthanc_id: str, series_orthanc_id: str, instance_orthanc_id: str = 'orthanc-instance') -> dict:
    """Orthanc's answer to POST /instances."""
    return {
        'ID': instance_orthanc_id,
        'ParentPatient': 'orthanc-patient',
        'ParentStudy': study_orthanc_id,
        'ParentSeries': series_orthanc_id,
        'Path': f'/instances/{instance_orthanc_id}',
        'Status': 'Success',
    }


# Instances and Orthanc's answers, ingested in this order by both paths.
NEW_SERIES = (_dicom_bytes('1.2.826.7.1', '1.2.826.7.1.1', '1.2.826.7.1.1.1'), _stored('orthanc-study-7', 'orthanc-series-7', 'i1'))
SAME_SERIES = (_dicom_bytes('1.2.826.7.1', '1.2.826.7.1.1', '1.2.826.7.1.1.2'), _stored('orthanc-study-7', 'orthanc-series-7', 'i2'))
UID_COLLISION = (_dicom_bytes('1.2.826.7.1', '1.2.826.7.1.1', '1.2.826.7.1.1.3', patient_id='PAT-2'), _stored('orthanc-study-8', 'orthanc-series-8', 'i3'))
NOT_DICOM = (b'not a dicom file', None)
INSTANCES = [NEW_SERIES, SAME_SERIES, UID_COLLISION, NOT_DICOM]


# One instance at a time: the mock of Orthanc answers in the order of the calls, and which of two instances with the same
# UIDs is stored first decides which one is the collision. With several in flight (PERF-11), the headers are read in worker
# threads and the calls may come in another order. The concurrent ingestions are tested by
# TestIngestInstance.test_concurrent_instances_of_a_new_series_are_all_ingested.
@override_settings(INGEST_CONCURRENCY=1)
class TestBothPathsGiveTheSameResult(TestCase):
    """The same instances, uploaded on the web or stored with STOW-RS, give the same rows."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='uploader', password='x')
        project = Project.objects.create(name='Ingestion')
        cls.web_album = Album.objects.create(name='Web', project=project)
        cls.stow_album = Album.objects.create(name='STOW', project=project)
        cls.web_album.stewards.add(cls.user)
        cls.stow_album.stewards.add(cls.user)
        cls.token = Token.objects.create(
            hash_token=hashlib.sha256(WRITE_TOKEN.encode()).hexdigest(),
            description='write',
            created_by=cls.user,
            album=cls.stow_album,
            can_read=True,
            can_write=True,
        )

    def setUp(self):
        self.client = Client(raise_request_exception=False, headers={'X-Upload-ID': str(uuid.uuid4())})
        patcher = patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
        self.delete_from_orthanc = patcher.start()
        self.addCleanup(patcher.stop)

    def _orthanc(self):
        return patch(STORE_IN_ORTHANC, new_callable=AsyncMock, side_effect=[stored for _, stored in INSTANCES if stored is not None])

    def _web_upload(self):
        self.client.force_login(self.user)
        files = [SimpleUploadedFile(f'{n}.dcm', content, content_type='application/dicom') for n, (content, _) in enumerate(INSTANCES)]
        with self._orthanc():
            response = self.client.post(f'{reverse("upload_dicom", kwargs={"album_id": self.web_album.album_id})}?source=file', {'file-dicom-input': files})
        self.assertEqual((response.status_code, response.context['type'], response.context['success_count']), (200, 'partial', 2))

    def _stow(self):
        body = b''.join(b'--' + BOUNDARY.encode() + b'\r\nContent-Type: application/dicom\r\n\r\n' + content + b'\r\n' for content, _ in INSTANCES)
        body += b'--' + BOUNDARY.encode() + b'--\r\n'
        with self._orthanc():
            response = self.client.post(
                reverse('dicomweb-studies'),
                data=body,
                content_type=f'multipart/related; type="application/dicom"; boundary={BOUNDARY}',
                HTTP_AUTHORIZATION=f'Bearer {WRITE_TOKEN}',
            )
        self.assertEqual(response.status_code, 202)
        return json.loads(response.content)

    def _state(self, album: Album) -> dict:
        return {
            'studies': list(Study.objects.values_list('orthanc_id', 'uid', 'accession_number', 'description', 'patient_id', 'patient_name').order_by('orthanc_id')),
            'series': list(Series.objects.values_list('orthanc_id', 'uid', 'description', 'modality', 'study__orthanc_id').order_by('orthanc_id')),
            'album_series': list(album.series.values_list('orthanc_id', flat=True).order_by('orthanc_id')),
            'orthanc_deletions': self.delete_from_orthanc.await_args_list,
        }

    def test_same_database_state(self):
        self._web_upload()
        web = self._state(self.web_album)
        Study.objects.all().delete()  # cascades to Series and the album links
        self.delete_from_orthanc.reset_mock()

        self._stow()
        stow = self._state(self.stow_album)

        self.assertEqual(web, stow)
        self.assertEqual(web['album_series'], ['orthanc-series-7'])
        self.assertEqual(len(web['orthanc_deletions']), 1)  # the colliding instance is removed from Orthanc again

    def test_stow_response_lists_stored_and_failed_instances(self):
        body = self._stow()

        stored = [item['00081155']['Value'][0] for item in body['00081199']['Value']]
        failed = [(item['00081155']['Value'][0], item['00081197']['Value'][0]) for item in body['00081198']['Value']]
        self.assertEqual(stored, ['1.2.826.7.1.1.1', '1.2.826.7.1.1.2'])
        self.assertEqual(failed, [('1.2.826.7.1.1.3', FailureReason.PROCESSING_FAILURE), ('', FailureReason.PROCESSING_FAILURE)])


class TestIngestInstance(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='uploader', password='x')
        cls.album = Album.objects.create(name='Album', project=Project.objects.create(name='Project'))

    async def test_success_creates_the_rows_and_links_the_series(self):
        content, stored = NEW_SERIES
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=stored) as store:
            result = await ingest_instance(io.BytesIO(content), album=self.album, actor=self.user)

        self.assertEqual((result.ok, result.sop_class_uid, result.sop_instance_uid, result.failure_code), (True, SOP_CLASS_UID, '1.2.826.7.1.1.1', None))
        store.assert_awaited_once()
        self.assertEqual(store.await_args.args[0].getvalue(), content)
        self.assertTrue(await self.album.series.filter(orthanc_id='orthanc-series-7').aexists())

    async def test_concurrent_instances_of_a_new_series_are_all_ingested(self):
        """A client sending the instances of a new series in parallel: the first one creates the series, the others join it.

        Each ORM call awaits, so the ingestions interleave as concurrent requests do: none may see the series created but not
        yet linked to the album (refused as a copy), nor the study of another ingestion as a UID collision.
        """
        sop_uids = [f'1.2.826.7.1.1.{n}' for n in range(1, 9)]

        async def store(dicom):
            await asyncio.sleep(0)
            return _stored('orthanc-study-7', 'orthanc-series-7', f'instance-{dicom.getvalue()[-8:].hex()}')

        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, side_effect=store), patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock) as delete:
            instances = [io.BytesIO(_dicom_bytes('1.2.826.7.1', '1.2.826.7.1.1', sop_uid)) for sop_uid in sop_uids]
            results = await asyncio.gather(*(ingest_instance(instance, album=self.album, actor=self.user) for instance in instances))

        self.assertEqual([(result.sop_instance_uid, result.ok, result.message) for result in results], [(sop_uid, True, '') for sop_uid in sop_uids])
        self.assertEqual([series.orthanc_id async for series in self.album.series.all()], ['orthanc-series-7'])
        self.assertEqual(await Study.objects.acount(), 1)
        delete.assert_not_awaited()

    async def test_audit_log_names_the_actor_and_album_without_patient_data(self):
        content, stored = NEW_SERIES
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=stored), self.assertLogs('apps.core.services.ingestion', level='INFO') as logs:
            await ingest_instance(io.BytesIO(content), album=self.album, actor=self.user)

        line = next(message for message in logs.output if 'ingested into album' in message)
        self.assertIn("'1.2.826.7.1.1.1'", line)
        self.assertIn(self.album.album_id, line)
        self.assertIn("user 'uploader'", line)
        self.assertNotIn('Secret', '\n'.join(logs.output))

    async def test_invalid_dicom_is_reported_without_calling_orthanc(self):
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock) as store, self.assertLogs('apps.core.services.ingestion', level='WARNING'):
            result = await ingest_instance(io.BytesIO(b'garbage'), album=self.album, actor=self.user)

        self.assertEqual((result.ok, result.sop_instance_uid, result.failure_code), (False, '', FailureReason.PROCESSING_FAILURE))
        store.assert_not_awaited()

    async def test_instance_of_another_study_is_refused_without_calling_orthanc(self):
        content, _ = NEW_SERIES
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock) as store, self.assertLogs('apps.core.services.ingestion', level='WARNING'):
            result = await ingest_instance(io.BytesIO(content), album=self.album, actor=self.user, study_uid='9.9.9')

        self.assertEqual((result.ok, result.sop_instance_uid, result.failure_code), (False, '1.2.826.7.1.1.1', FailureReason.PROCESSING_FAILURE))
        store.assert_not_awaited()

    async def test_orthanc_unavailable_is_reported_and_writes_no_rows(self):
        content, _ = NEW_SERIES
        error = httpx.ConnectError('Orthanc is down')
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, side_effect=error), self.assertLogs('apps.core.services.ingestion', level='WARNING'):
            result = await ingest_instance(io.BytesIO(content), album=self.album, actor=self.user)

        self.assertEqual((result.ok, result.message), (False, 'Orthanc is down'))
        self.assertFalse(await Series.objects.aexists())

    async def test_unexpected_error_is_reported_with_its_stack_trace(self):
        content, _ = NEW_SERIES
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value={}), self.assertLogs('apps.core.services.ingestion', level='ERROR') as logs:
            result = await ingest_instance(io.BytesIO(content), album=self.album, actor=self.user)

        self.assertFalse(result.ok)
        self.assertIn('Traceback', logs.output[0])


class TestLenientTags(TestCase):
    """An instance Orthanc accepted is added to the album whatever its descriptive tags hold: only the study and series UIDs are required."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='uploader', password='x')
        cls.album = Album.objects.create(name='Album', project=Project.objects.create(name='Project'))

    def setUp(self):
        patcher = patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
        self.delete_from_orthanc = patcher.start()
        self.addCleanup(patcher.stop)

    async def _ingest(self, status: str = 'Success', **tags):
        content = _dicom_bytes('1.2.826.9.1', '1.2.826.9.1.1', '1.2.826.9.1.1.1', **tags)
        stored = {**_stored('orthanc-study-9', 'orthanc-series-9', 'orthanc-instance-9'), 'Status': status}
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=stored) as store:
            result = await ingest_instance(io.BytesIO(content), album=self.album, actor=self.user)
        return result, store

    async def test_empty_dates_and_times_are_stored_blank(self):
        result, _ = await self._ingest(StudyDate='', StudyTime='', SeriesDate='', SeriesTime='')

        self.assertTrue(result.ok, result.message)
        series = await Series.objects.select_related('study').aget(orthanc_id='orthanc-series-9')
        self.assertEqual((series.study.date, series.study.time, series.date, series.time), (None, None, None, None))

    async def test_partial_and_legacy_formats_are_read(self):
        result, _ = await self._ingest(StudyDate='2026.01.02', StudyTime='1230', SeriesDate='20260103', SeriesTime='12:30:45.5')

        self.assertTrue(result.ok, result.message)
        series = await Series.objects.select_related('study').aget(orthanc_id='orthanc-series-9')
        self.assertEqual((series.study.date, series.study.time), (date(2026, 1, 2), time(12, 30)))
        self.assertEqual((series.date, series.time), (date(2026, 1, 3), time(12, 30, 45, 500000)))

    async def test_malformed_dates_and_times_are_stored_blank_and_logged_by_tag(self):
        with self.assertLogs('apps.core.services.dicom_tags', level='WARNING') as logs:
            result, _ = await self._ingest(StudyDate='20261301', StudyTime='250000', SeriesTime='noon')

        self.assertTrue(result.ok, result.message)
        series = await Series.objects.select_related('study').aget(orthanc_id='orthanc-series-9')
        self.assertEqual((series.study.date, series.study.time, series.time), (None, None, None))
        output = '\n'.join(logs.output)
        for tag in ('StudyDate (0008,0020)', 'StudyTime (0008,0030)', 'SeriesTime (0008,0031)'):
            self.assertIn(tag, output)
        self.assertNotIn('20261301', output)

    async def test_long_texts_are_cut_to_the_column_size(self):
        result, _ = await self._ingest(StudyDescription='x' * 300, Modality='VERYLONGMODALITY')

        self.assertTrue(result.ok, result.message)
        series = await Series.objects.select_related('study').aget(orthanc_id='orthanc-series-9')
        self.assertEqual((len(series.study.description), series.modality), (255, 'VERYLONGMO'))

    async def test_missing_study_uid_is_reported_by_tag_without_calling_orthanc(self):
        with self.assertLogs('apps.core.services.ingestion', level='WARNING'):
            result, store = await self._ingest(StudyInstanceUID=None)

        self.assertEqual((result.ok, result.message), (False, 'The instance has no StudyInstanceUID (0020,000D).'))
        store.assert_not_awaited()

    async def test_unexpected_error_after_storing_is_explained_and_the_instance_removed_from_orthanc(self):
        with (
            patch('apps.core.services.ingestion.Series.objects.create', side_effect=ValidationError('“” value has an invalid format.')),
            self.assertLogs('apps.core.services.ingestion', level='ERROR'),
        ):
            result, _ = await self._ingest()

        self.assertFalse(result.ok)
        self.assertEqual(result.message, 'Accepted by Orthanc, but could not be added to the album (ValidationError: “” value has an invalid format.)')
        self.delete_from_orthanc.assert_awaited_once_with('orthanc-instance-9')

    async def test_failed_instance_orthanc_already_had_is_left_there(self):
        """Orthanc answers "AlreadyStored" for an instance it already had: it may hold data outside of Isengard."""
        with (
            patch('apps.core.services.ingestion.Series.objects.create', side_effect=RuntimeError('database down')),
            self.assertLogs('apps.core.services.ingestion', level='ERROR'),
        ):
            result, _ = await self._ingest(status='AlreadyStored')

        self.assertFalse(result.ok)
        self.delete_from_orthanc.assert_not_awaited()

    async def test_failed_removal_from_orthanc_keeps_the_original_error(self):
        self.delete_from_orthanc.side_effect = httpx.ConnectError('Orthanc is down')
        with (
            patch('apps.core.services.ingestion.Series.objects.create', side_effect=RuntimeError('database down')),
            self.assertLogs('apps.core.services.ingestion', level='ERROR') as logs,
        ):
            result, _ = await self._ingest()

        self.assertEqual(result.message, 'Accepted by Orthanc, but could not be added to the album (RuntimeError: database down)')
        self.assertTrue(any("Could not remove the failed instance 'orthanc-instance-9'" in line for line in logs.output))


class TestReadTime(SimpleTestCase):
    @staticmethod
    def _read(value: str):
        with config.disable_value_validation():
            dataset = Dataset({0x00080030: DataElement(0x00080030, 'TM', value)})
        return read_time(dataset, 'StudyTime')

    def test_dicom_time_formats_are_read(self):
        cases = {
            '12': time(12),
            '1230': time(12, 30),
            '123045': time(12, 30, 45),
            '123045.1': time(12, 30, 45, 100000),
            '123045.1234567': time(12, 30, 45, 123456),
            '235960': time(23, 59, 59),
            ' 123045 ': time(12, 30, 45),
            '12:30:45': time(12, 30, 45),
            '': None,
        }
        for value, expected in cases.items():
            with self.subTest(value=value), self.assertNoLogs('apps.core.services.dicom_tags'):
                self.assertEqual(self._read(value), expected)

    def test_malformed_times_are_blank_and_logged(self):
        for value in ('240000', '1', '12h30', '126000'):
            with self.subTest(value=value), self.assertLogs('apps.core.services.dicom_tags', level='WARNING'):
                self.assertIsNone(self._read(value))


class TestAppBoundaries(SimpleTestCase):
    def test_dicomweb_does_not_import_album_views(self):
        for path in (Path(settings.BASE_DIR) / 'apps' / 'dicomweb').rglob('*.py'):
            self.assertNotIn('apps.albums.views', path.read_text(), path)


class TestDeferredValues(TestCase):
    """A forged element declaring a huge length before the pixel data is not loaded in memory: ``_read_headers`` defers any value
    above DEFERRED_VALUE_SIZE, and the tags Isengard copies read as absent when deferred (F6 of the 2026-11-07 assessment)."""

    PRIVATE_TAG = 0x00091010

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='uploader', password='x')
        cls.album = Album.objects.create(name='Album', project=Project.objects.create(name='Project'))

    @classmethod
    def _with_large_private_element(cls, size: int = 3 * 1024 * 1024) -> bytes:
        dataset = pydicom.dcmread(io.BytesIO(_dicom_bytes('1.2.3', '1.2.3.4', '1.2.3.4.5')))
        dataset.add_new(cls.PRIVATE_TAG, 'OB', b'\0' * size)  # (0009,1010): before the pixel data
        buffer = io.BytesIO()
        dataset.save_as(buffer, enforce_file_format=True)
        return buffer.getvalue()

    def test_a_large_value_before_the_pixel_data_is_left_unread(self):
        dataset = _read_headers(io.BytesIO(self._with_large_private_element()))

        self.assertEqual(required_uid(dataset, 'StudyInstanceUID'), '1.2.3')
        self.assertIsNone(dataset.get_item(self.PRIVATE_TAG, keep_deferred=True).value)

    async def test_an_instance_with_such_an_element_is_ingested(self):
        content = self._with_large_private_element()
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=_stored('orthanc-study-d', 'orthanc-series-d')) as store:
            result = await ingest_instance(io.BytesIO(content), album=self.album, actor=self.user)

        self.assertEqual((result.ok, result.sop_instance_uid), (True, '1.2.3.4.5'))
        self.assertEqual(store.await_args.args[0].getvalue(), content)
        self.assertTrue(await self.album.series.filter(orthanc_id='orthanc-series-d').aexists())

    def test_a_deferred_text_tag_reads_blank_instead_of_being_loaded(self):
        content = _dicom_bytes('1.2.3', '1.2.3.4', '1.2.3.4.5', StudyDescription='x' * (2 * 1024 * 1024))

        dataset = _read_headers(io.BytesIO(content))

        with self.assertLogs('apps.core.services.dicom_tags', level='WARNING') as logs:
            self.assertEqual(read_text(dataset, 'StudyDescription', 255), '')
        self.assertIn('StudyDescription (0008,1030) is not of a plausible length, stored blank', logs.output[0])
        self.assertEqual(required_uid(dataset, 'StudyInstanceUID'), '1.2.3')

    def test_a_deferred_uid_counts_as_missing(self):
        content = _dicom_bytes('1.2.3', '1.2.3.4', '1.2.3.4.5', SeriesInstanceUID='1' * (2 * 1024 * 1024))

        dataset = _read_headers(io.BytesIO(content))

        with self.assertRaises(MissingTag):
            required_uid(dataset, 'SeriesInstanceUID')
