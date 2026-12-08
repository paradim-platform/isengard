"""PERF-5 (#117): a web upload reads and parses its files in a worker thread, so other requests are served meanwhile."""

import asyncio
import io
import threading
import uuid
import zipfile
from unittest.mock import AsyncMock, patch

import pydicom
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from apps.albums.models import Album, AlbumMembership, Project
from apps.albums.views.albums import upload as upload_views
from apps.core.services.ingestion import ingest_instance

User = get_user_model()

FRAMES, ROWS, COLUMNS = 50, 256, 256
STORE_IN_ORTHANC = 'apps.core.services.ingestion.store_instance'
STORED = {'ID': 'orthanc-instance', 'ParentStudy': 'orthanc-study', 'ParentSeries': 'orthanc-series', 'Status': 'Success'}


def _multiframe_dicom() -> bytes:
    ds = Dataset()
    ds.PatientID = 'PERF-5'
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.SOPInstanceUID = generate_uid()
    ds.SOPClassUID = '1.2.840.10008.5.1.4.1.1.7.3'
    ds.Modality = 'OT'
    ds.NumberOfFrames = FRAMES
    ds.Rows, ds.Columns = ROWS, COLUMNS
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = 'MONOCHROME2'
    ds.BitsAllocated = ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 0
    ds.PixelData = b'\x00\x01' * (FRAMES * ROWS * COLUMNS)
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    buffer = io.BytesIO()
    ds.save_as(buffer, enforce_file_format=True)
    return buffer.getvalue()


class TestUploadDoesNotBlockTheEventLoop(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Upload Project')
        cls.album = Album.objects.create(name='Upload Album', category='acquisition', project=project)
        cls.uploader = User.objects.create_user(username='perf_uploader', password='x')
        AlbumMembership.objects.create(album=cls.album, user=cls.uploader, can_upload=True)
        cls.dicom = _multiframe_dicom()

    def setUp(self):
        self.async_client.force_login(self.uploader)
        self.url = f'{reverse("upload_dicom", kwargs={"album_id": self.album.album_id})}?source=file'

    async def _while_serving_another_request(self, work, blocking_target: str, real) -> list:
        """Await ``work`` while ``blocking_target`` only returns once the event loop has served another coroutine.

        Were it called on the event loop, that coroutine could not run until it returns: it fails instead of hanging.
        Returns what each call to ``blocking_target`` returned.
        """
        started, served = threading.Event(), threading.Event()
        results = []

        def blocking_call(*args, **kwargs):
            started.set()
            if not served.wait(timeout=5):
                raise AssertionError(f'{blocking_target} blocked the event loop')
            results.append(real(*args, **kwargs))
            return results[-1]

        async def other_request():
            while not started.is_set():  # noqa: ASYNC110 (a threading.Event, set from the worker thread)
                await asyncio.sleep(0.001)
            served.set()

        with patch(blocking_target, autospec=True, side_effect=blocking_call), patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=STORED):
            await asyncio.gather(work, other_request())
        self.assertTrue(await self.album.series.filter(orthanc_id=STORED['ParentSeries']).aexists())
        return results

    async def test_dicom_is_parsed_off_the_event_loop_without_its_pixel_data(self):
        ingestion = ingest_instance(io.BytesIO(self.dicom), album=self.album, actor=self.uploader)

        [dataset] = await self._while_serving_another_request(ingestion, 'apps.core.services.ingestion.pydicom.dcmread', pydicom.dcmread)

        self.assertEqual(dataset.NumberOfFrames, FRAMES)
        self.assertNotIn('PixelData', dataset)

    async def test_zip_is_extracted_off_the_event_loop(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('instance.dcm', self.dicom)
        upload = SimpleUploadedFile('instances.zip', buffer.getvalue(), content_type='application/zip')
        responses = []

        async def post():
            responses.append(await self.async_client.post(self.url, {'file-dicom-input': upload}, headers={'X-Upload-ID': str(uuid.uuid4())}))

        extracted = await self._while_serving_another_request(post(), 'apps.albums.views.albums.upload._extract_member', upload_views._extract_member)

        self.assertEqual(responses[0].context['type'], 'success', responses[0].context['failed_files'])
        self.assertEqual(len(extracted), 1)
