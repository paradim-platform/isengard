"""With Orthanc down, the web views answer a clean 503 (page, HTMX fragment or JSON), never a 500.

The outage is real: Orthanc is configured on a closed port, nothing is mocked.
"""

import io
import uuid

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from apps.albums.models import Album, AlbumMembership, Project, UploadJob
from apps.core.models import Series, Study

DEAD_ORTHANC = {'ORTHANC_URL': 'http://127.0.0.1:9', 'ORTHANC_USERNAME': 'x', 'ORTHANC_PASSWORD': 'x'}

User = get_user_model()


def _dicom_file() -> SimpleUploadedFile:
    ds = Dataset()
    ds.PatientID = 'PAT-outage'
    ds.StudyInstanceUID = '1.2.826.0.7.1'
    ds.SeriesInstanceUID = '1.2.826.0.7.1.1'
    ds.SOPInstanceUID = '1.2.826.0.7.1.1.1'
    ds.SOPClassUID = '1.2.840.10008.5.1.4.1.1.7'
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    buffer = io.BytesIO()
    ds.save_as(buffer, enforce_file_format=True)
    return SimpleUploadedFile('instance.dcm', buffer.getvalue(), content_type='application/dicom')


@override_settings(ORTHANC=DEAD_ORTHANC)
class TestViewsWithOrthancDown(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Outage Project')
        cls.album = Album.objects.create(name='Outage', category='acquisition', project=project)
        cls.study = Study.objects.create(orthanc_id='orthanc-study-outage', uid='1.2.826.0.7.9')
        cls.series = Series.objects.create(orthanc_id='orthanc-series-outage', uid='1.2.826.0.7.9.1', modality='CT', study=cls.study)
        cls.album.series.add(cls.series)
        cls.member = User.objects.create_user(username='outage-member', password='x')
        AlbumMembership.objects.create(album=cls.album, user=cls.member, can_upload=True, can_download=True)

    def setUp(self):
        self.client = Client(raise_request_exception=False)
        self.client.force_login(self.member)

    def assertServiceUnavailable(self, response):
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response['Retry-After'], '30')
        self.assertNotIn(b'127.0.0.1', response.content)

    def test_download_answers_the_error_page(self):
        url = reverse('download_series', kwargs={'album_id': self.album.album_id})

        response = self.client.post(url, {'selected_series_orthanc_ids': self.series.orthanc_id})

        self.assertServiceUnavailable(response)
        self.assertTemplateUsed(response, 'orthanc_error.html')

    def test_htmx_upload_answers_a_fragment(self):
        url = f'{reverse("upload_dicom", kwargs={"album_id": self.album.album_id})}?source=file'

        response = self.client.post(url, {'file-dicom-input': _dicom_file()}, headers={'HX-Request': 'true', 'X-Upload-ID': str(uuid.uuid4())})

        self.assertServiceUnavailable(response)
        self.assertContains(response, 'temporarily unavailable', status_code=503)
        self.assertNotIn(b'<html', response.content)
        self.assertFalse(Series.objects.filter(uid='1.2.826.0.7.1.1').exists())
        self.assertFalse(UploadJob.objects.exists())

    def test_thumbnail(self):
        # A thumbnail not on disk yet is rendered by Orthanc: down, the image answers 503 (the page itself still renders).
        url = self.client.get(reverse('study_series', kwargs={'album_id': self.album.album_id, 'study_id': self.study.orthanc_id})).context['series'][0].thumbnail_url

        self.assertServiceUnavailable(self.client.get(url))

    def test_series_list_still_renders_without_instance_counts(self):
        url = reverse('study_series', kwargs={'album_id': self.album.album_id, 'study_id': self.study.orthanc_id})

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context['series'][0].instances_count)
