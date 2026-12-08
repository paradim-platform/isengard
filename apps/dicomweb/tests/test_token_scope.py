"""ARCH-4 (#122) / SEC-11 (#92): a study-scoped token only reaches its study, even within its album.

Orthanc is mocked: refusals happen before any call to it, which the tests check too.
"""

import hashlib
import io
import json
from unittest.mock import AsyncMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from apps.albums.models import Album, Project, Token
from apps.core.models import Series, Study
from apps.core.tests.orthanc_stubs import studies_asked, studies_found

STUDY_TOKEN = 'study-scoped-token'
ALBUM_TOKEN = 'album-wide-token'

STUDY_UID = '1.2.840.777777.1'
SERIES_UID = '1.2.840.777777.1.1'
OTHER_STUDY_UID = '1.2.840.777777.2'
OTHER_SERIES_UID = '1.2.840.777777.2.1'

SOP_CLASS_UID = '1.2.840.10008.5.1.4.1.1.7'
BOUNDARY = 'SCOPE'
NOT_AUTHORIZED = 0x0124


def _dicom_bytes(study_uid: str, series_uid: str, sop_uid: str) -> bytes:
    ds = Dataset()
    ds.PatientID = 'PAT-SCOPE'
    ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.SOPInstanceUID, ds.SOPClassUID = study_uid, series_uid, sop_uid, SOP_CLASS_UID
    ds.Modality = 'CT'
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID, ds.file_meta.MediaStorageSOPInstanceUID = SOP_CLASS_UID, sop_uid
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return f'--{BOUNDARY}\r\nContent-Type: application/dicom\r\n\r\n'.encode() + buf.getvalue() + f'\r\n--{BOUNDARY}--\r\n'.encode()


class StudyScopedTokenTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = User.objects.create_user(username='scope-user', password='x')
        cls.album = Album.objects.create(name='Scope album', project=Project.objects.create(name='Scope'))
        cls.album.stewards.add(user)

        cls.study = Study.objects.create(orthanc_id='orthanc-study-scope', uid=STUDY_UID)
        other_study = Study.objects.create(orthanc_id='orthanc-study-other', uid=OTHER_STUDY_UID)
        cls.album.series.add(
            Series.objects.create(orthanc_id='orthanc-series-scope', uid=SERIES_UID, study=cls.study, modality='CT'),
            Series.objects.create(orthanc_id='orthanc-series-other', uid=OTHER_SERIES_UID, study=other_study, modality='MR'),
        )

        for raw, study in ((STUDY_TOKEN, cls.study), (ALBUM_TOKEN, None)):
            Token.objects.create(hash_token=hashlib.sha256(raw.encode()).hexdigest(), description=raw, album=cls.album, study=study, created_by=user, can_read=True, can_write=True)

    def _get(self, url, token=STUDY_TOKEN, accept='application/dicom+json'):
        return self.client.get(url, HTTP_AUTHORIZATION=f'Bearer {token}', HTTP_ACCEPT=accept)

    def _post(self, url, body):
        return self.client.post(url, data=body, content_type=f'multipart/related; type="application/dicom"; boundary={BOUNDARY}', HTTP_AUTHORIZATION=f'Bearer {STUDY_TOKEN}')

    # ------------------------------------------------------------------ QIDO

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=studies_found(lambda orthanc_id: {'MainDicomTags': {'StudyInstanceUID': orthanc_id}}))
    def test_search_studies_only_lists_the_token_study(self, studies_tags):
        response = self._get(reverse('dicomweb-studies'))

        self.assertEqual([item['0020000D']['Value'] for item in response.json()], [['orthanc-study-scope']])
        self.assertEqual(studies_asked(studies_tags), ['orthanc-study-scope'])

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=studies_found(lambda orthanc_id: {'MainDicomTags': {'StudyInstanceUID': orthanc_id}}))
    def test_album_wide_token_still_lists_every_study(self, _):
        response = self._get(reverse('dicomweb-studies'), token=ALBUM_TOKEN)

        self.assertEqual(len(response.json()), 2)

    @patch('apps.core.services.orthanc.series_of_study', new_callable=AsyncMock)
    def test_series_of_another_study_of_the_album_are_not_found(self, mock_series):
        response = self._get(reverse('qido-series', kwargs={'study_uid': OTHER_STUDY_UID}))

        self.assertEqual(response.status_code, 404)
        mock_series.assert_not_awaited()

    @patch('apps.core.services.orthanc.series_of_study', new_callable=AsyncMock)
    def test_series_of_the_token_study_are_found(self, mock_series):
        mock_series.return_value = [{'ID': 'orthanc-series-scope', 'MainDicomTags': {'SeriesInstanceUID': SERIES_UID}, 'Instances': []}]

        response = self._get(reverse('qido-series', kwargs={'study_uid': STUDY_UID}))

        self.assertEqual(response.status_code, 200)

    # ------------------------------------------------------------------ WADO

    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    def test_metadata_of_a_series_of_another_study_is_not_served(self, mock_instances):
        url = reverse('wado-series-metadata', kwargs={'study_uid': OTHER_STUDY_UID, 'series_uid': OTHER_SERIES_UID})

        self.assertEqual(self._get(url).status_code, 404)
        mock_instances.assert_not_awaited()

    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    def test_metadata_of_another_study_is_not_served(self, mock_instances):
        self.assertEqual(self._get(reverse('wado-study-metadata', kwargs={'study_uid': OTHER_STUDY_UID})).status_code, 404)
        mock_instances.assert_not_awaited()

    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    def test_another_study_is_not_served(self, mock_instances):
        url = reverse('dicomweb-study', kwargs={'study_uid': OTHER_STUDY_UID})

        self.assertEqual(self._get(url, accept='multipart/related; type="application/dicom"').status_code, 404)
        mock_instances.assert_not_awaited()

    # ------------------------------------------------------------------ STOW

    @patch('apps.core.services.orthanc.post_instance', new_callable=AsyncMock)
    def test_instance_of_another_study_is_refused(self, mock_store):
        response = self._post(reverse('dicomweb-studies'), _dicom_bytes(OTHER_STUDY_UID, OTHER_SERIES_UID, '1.2.840.777777.2.1.9'))

        self.assertEqual(response.status_code, 409)
        failures = json.loads(response.content)['00081198']['Value']
        self.assertEqual([f['00081197']['Value'][0] for f in failures], [NOT_AUTHORIZED])
        mock_store.assert_not_awaited()

    @patch('apps.core.services.orthanc.post_instance', new_callable=AsyncMock)
    def test_storing_into_another_study_is_not_found(self, mock_store):
        url = reverse('dicomweb-study', kwargs={'study_uid': OTHER_STUDY_UID})

        response = self._post(url, _dicom_bytes(OTHER_STUDY_UID, OTHER_SERIES_UID, '1.2.840.777777.2.1.9'))

        self.assertEqual(response.status_code, 404)
        mock_store.assert_not_awaited()
