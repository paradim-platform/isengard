"""An Orthanc failure gets a DICOM-JSON error on every DICOMweb endpoint: 503 when it is down, never an HTML 500.

The outage is real: Orthanc is configured on a closed port, nothing is mocked. A failing storage is Orthanc's own answer,
served through the real client (apps.core.tests.test_orthanc.fake_orthanc).
"""

import hashlib
import json
from unittest.mock import AsyncMock, patch

import httpx
from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.albums.models import Album, Project, Token
from apps.core.models import Series, Study
from apps.core.services import orthanc
from apps.core.tests.test_orthanc import fake_orthanc
from apps.dicomweb.tests.test_stow import STOW_CONTENT_TYPE, _dicom_bytes, _multipart

DEAD_ORTHANC = {'ORTHANC_URL': 'http://127.0.0.1:9', 'ORTHANC_USERNAME': 'x', 'ORTHANC_PASSWORD': 'x'}
RAW_TOKEN = 'test-orthanc-errors-token'
STUDY_UID = '1.2.840.555555.1'
SERIES_UID = '1.2.840.555555.1.1'
INSTANCE_UID = '1.2.840.555555.1.1.1'
ACCEPT_BINARY = 'multipart/related; type="application/dicom"'


@override_settings(ORTHANC=DEAD_ORTHANC)
class TestDicomwebWithOrthancDown(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = User.objects.create_user(username='orthanc-down', password='x')
        project = Project.objects.create(name='Orthanc down')
        album = Album.objects.create(name='Album orthanc down', project=project)
        album.stewards.add(user)
        study = Study.objects.create(orthanc_id='orthanc-study-down', uid=STUDY_UID)
        series = Series.objects.create(orthanc_id='orthanc-series-down', uid=SERIES_UID, study=study, modality='CT')
        album.series.add(series)
        Token.objects.create(
            hash_token=hashlib.sha256(RAW_TOKEN.encode()).hexdigest(),
            description='t',
            created_by=user,
            album=album,
            can_read=True,
            can_write=True,
        )

    def setUp(self):
        self.client = Client(raise_request_exception=False, HTTP_AUTHORIZATION=f'Bearer {RAW_TOKEN}')

    def assertServiceUnavailable(self, response):
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response['Content-Type'], 'application/dicom+json')
        self.assertEqual(response['Retry-After'], '30')
        reason = json.loads(response.content)['reason']
        self.assertIn('unavailable', reason)
        self.assertNotIn('127.0.0.1', reason)

    def test_qido_search_studies(self):
        self.assertServiceUnavailable(self.client.get(reverse('dicomweb-studies'), HTTP_ACCEPT='application/dicom+json'))

    def test_qido_search_instances(self):
        url = reverse('qido-instances', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID})
        self.assertServiceUnavailable(self.client.get(url, HTTP_ACCEPT='application/dicom+json'))

    def test_wado_retrieve_series(self):
        url = reverse('wado-series', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID})
        self.assertServiceUnavailable(self.client.get(url, HTTP_ACCEPT=ACCEPT_BINARY))

    def test_wado_retrieve_instance(self):
        url = reverse('wado-instance', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID, 'instance_uid': INSTANCE_UID})
        self.assertServiceUnavailable(self.client.get(url, HTTP_ACCEPT=ACCEPT_BINARY))

    def test_wado_series_metadata(self):
        url = reverse('wado-series-metadata', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID})
        self.assertServiceUnavailable(self.client.get(url, HTTP_ACCEPT='application/dicom+json'))

    def test_wado_study_metadata(self):
        url = reverse('wado-study-metadata', kwargs={'study_uid': STUDY_UID})
        self.assertServiceUnavailable(self.client.get(url, HTTP_ACCEPT='application/dicom+json'))

    def test_wado_series_rendered(self):
        url = reverse('wado-series-rendered', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID})
        self.assertServiceUnavailable(self.client.get(url, HTTP_ACCEPT='image/jpeg'))

    def test_stow_store_instances(self):
        body = _multipart([_dicom_bytes(study_uid=STUDY_UID, series_uid=SERIES_UID, sop_uid=INSTANCE_UID)])
        self.assertServiceUnavailable(self.client.post(reverse('dicomweb-studies'), data=body, content_type=STOW_CONTENT_TYPE))

    def test_stow_when_orthanc_cannot_write_to_its_storage(self):
        """A full storage (an object storage bucket over quota) fails every instance: an outage, not a 409 per instance."""
        body = _multipart([_dicom_bytes(study_uid=STUDY_UID, series_uid=SERIES_UID, sop_uid=INSTANCE_UID)])
        with fake_orthanc(lambda request: httpx.Response(500, json={'HttpStatus': 500, 'OrthancStatus': 32, 'Uri': '/instances'})):
            response = self.client.post(reverse('dicomweb-studies'), data=body, content_type=STOW_CONTENT_TYPE)

        self.assertServiceUnavailable(response)

    def test_a_resource_orthanc_lost_is_not_found(self):
        with patch.object(orthanc, 'series_instances', new_callable=AsyncMock, side_effect=orthanc.OrthancNotFound('gone')):
            url = reverse('qido-instances', kwargs={'study_uid': STUDY_UID, 'series_uid': SERIES_UID})
            response = self.client.get(url, HTTP_ACCEPT='application/dicom+json')

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response['Content-Type'], 'application/dicom+json')

    def test_an_instance_orthanc_rejects_is_listed_as_failed(self):
        """Orthanc refusing one instance is a failure of that instance (409 + Failed SOP Sequence), not of the request."""
        body = _multipart([_dicom_bytes(study_uid=STUDY_UID, series_uid=SERIES_UID, sop_uid=INSTANCE_UID)])
        with patch.object(orthanc, 'post_instance', new_callable=AsyncMock, side_effect=orthanc.OrthancRejected('400')):
            response = self.client.post(reverse('dicomweb-studies'), data=body, content_type=STOW_CONTENT_TYPE)

        self.assertEqual(response.status_code, 409)
        self.assertIn('00081198', json.loads(response.content))
