"""A token of a sub-album reaches the series its album inherits from its parent albums.

The TotalSegmentator workflow: a pipeline reads the CT of the acquisition album through a token of the algorithm album
(a sub-album of it), then stores its segmentation into the same study, which lands in the algorithm album only.

Orthanc is mocked: refusals happen before any call to it.
"""

import hashlib
import io
import json
from unittest.mock import AsyncMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from apps.albums.models import Album, AlbumMembership, Project, Token
from apps.core.models import Series, Study
from apps.core.tests.orthanc_stubs import studies_found

User = get_user_model()

STORE_IN_ORTHANC = 'apps.core.services.ingestion.store_instance'
DELETE_FROM_ORTHANC = 'apps.core.services.ingestion.delete_orthanc_instance'

STUDY_UID = '1.2.840.555.1'
CT_UID = '1.2.840.555.1.1'
SEG_UID = '1.2.840.555.1.2'
SOP_CLASS_UID = '1.2.840.10008.5.1.4.1.1.66.4'
BOUNDARY = 'SUBALBUM'
NOT_AUTHORIZED = 0x0124

READ_TOKEN = 'sub-album-read-token'
WRITE_TOKEN = 'sub-album-write-token'
STUDY_TOKEN = 'sub-album-study-token'


def _multipart(series_uid: str, sop_uid: str) -> bytes:
    ds = Dataset()
    ds.PatientID = 'PAT-SUB'
    ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.SOPInstanceUID, ds.SOPClassUID = STUDY_UID, series_uid, sop_uid, SOP_CLASS_UID
    ds.Modality = 'SEG'
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID, ds.file_meta.MediaStorageSOPInstanceUID = SOP_CLASS_UID, sop_uid
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    buffer = io.BytesIO()
    ds.save_as(buffer, enforce_file_format=True)
    return f'--{BOUNDARY}\r\nContent-Type: application/dicom\r\n\r\n'.encode() + buffer.getvalue() + f'\r\n--{BOUNDARY}--\r\n'.encode()


def _stored(series_orthanc_id: str, status: str = 'Success') -> dict:
    """Orthanc's answer to POST /instances."""
    return {'ID': 'orthanc-instance', 'ParentPatient': 'orthanc-patient', 'ParentStudy': 'orthanc-study', 'ParentSeries': series_orthanc_id, 'Status': status}


class SubAlbumTokenTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Sub-album tokens')
        cls.acquisition = Album.objects.create(name='Acquisition', category='acquisition', project=project)
        cls.algorithm = Album.objects.create(name='Algorithm', category='algorithm', project=project, parent=cls.acquisition)

        cls.study = Study.objects.create(orthanc_id='orthanc-study', uid=STUDY_UID)
        cls.ct = Series.objects.create(orthanc_id='orthanc-ct', uid=CT_UID, modality='CT', study=cls.study)
        cls.acquisition.series.add(cls.ct)

        # Downloads from the acquisition album: may read it through a token of the algorithm album.
        cls.curator = User.objects.create_user(username='curator', password='x')
        AlbumMembership.objects.create(album=cls.acquisition, user=cls.curator, can_download=True)
        AlbumMembership.objects.create(album=cls.algorithm, user=cls.curator, can_upload=True, can_create_token=True, can_download=True)
        # Only sees the acquisition album.
        cls.researcher = User.objects.create_user(username='researcher', password='x')
        AlbumMembership.objects.create(album=cls.acquisition, user=cls.researcher)
        AlbumMembership.objects.create(album=cls.algorithm, user=cls.researcher, can_upload=True, can_create_token=True, can_download=True)

        cls.read_token = cls._token(READ_TOKEN, cls.curator, can_read=True)
        cls.write_token = cls._token(WRITE_TOKEN, cls.researcher, can_write=True)
        cls.study_token = cls._token(STUDY_TOKEN, cls.researcher, can_read=True, study=cls.study)

    @classmethod
    def _token(cls, raw: str, creator, **fields) -> Token:
        # The scope these tests are about: the reads of the sub-album's token reach its parent albums too. Stored for a token
        # that reads only, as create_album_token does: a write-only token keeps False.
        if fields.get('can_read') or fields.get('can_read_metadata'):
            fields.setdefault('reads_parent_albums', True)
        return Token.objects.create(hash_token=hashlib.sha256(raw.encode()).hexdigest(), description=raw, album=cls.algorithm, created_by=creator, **fields)

    def _get(self, url, token=READ_TOKEN):
        return self.client.get(url, HTTP_AUTHORIZATION=f'Bearer {token}', HTTP_ACCEPT='application/dicom+json')

    def _stow(self, body, token=WRITE_TOKEN):
        url = reverse('dicomweb-study', kwargs={'study_uid': STUDY_UID})
        return self.client.post(url, data=body, content_type=f'multipart/related; type="application/dicom"; boundary={BOUNDARY}', HTTP_AUTHORIZATION=f'Bearer {token}')


class TestReadingThroughASubAlbumToken(SubAlbumTokenTestCase):
    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock, side_effect=studies_found(lambda _: {'MainDicomTags': {'StudyInstanceUID': STUDY_UID}}))
    def test_the_studies_of_the_parent_album_are_listed(self, _):
        response = self._get(reverse('dicomweb-studies'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual([item['0020000D']['Value'] for item in response.json()], [[STUDY_UID]])
        self.assertEqual(response.json()[0]['00080061']['Value'], ['CT'])

    @patch('apps.core.services.orthanc.series_of_study', new_callable=AsyncMock)
    def test_an_inherited_series_is_served(self, series_of_study):
        series_of_study.return_value = [{'ID': 'orthanc-ct', 'MainDicomTags': {'SeriesInstanceUID': CT_UID}, 'Instances': ['i1']}]

        response = self._get(reverse('qido-series', kwargs={'study_uid': STUDY_UID}))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]['0020000E']['Value'], [CT_UID])

    @patch('apps.core.services.orthanc.instance_tags', new_callable=AsyncMock)
    @patch('apps.core.services.orthanc.series_instances', new_callable=AsyncMock)
    def test_the_metadata_of_a_study_include_the_inherited_series_and_its_own(self, series_instances, instance_tags):
        self.algorithm.series.add(Series.objects.create(orthanc_id='orthanc-seg', uid=SEG_UID, modality='SEG', study=self.study))
        series_instances.side_effect = lambda series_orthanc_id: [{'ID': f'{series_orthanc_id}-1'}]
        instance_tags.side_effect = lambda instance_orthanc_id: {'SeriesInstanceUID': {'orthanc-ct-1': CT_UID, 'orthanc-seg-1': SEG_UID}[instance_orthanc_id]}

        response = self._get(reverse('wado-study-metadata', kwargs={'study_uid': STUDY_UID}))

        self.assertEqual(response.status_code, 200)
        self.assertEqual([item['0020000E']['Value'] for item in response.json()], [[CT_UID], [SEG_UID]])

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock)
    def test_an_integration_token_stops_reading_once_its_creator_loses_can_download_on_the_parent(self, studies_tags):
        AlbumMembership.objects.filter(album=self.acquisition, user=self.curator).update(can_download=False)

        response = self._get(reverse('dicomweb-studies'))

        self.assertEqual(response.status_code, 401)
        studies_tags.assert_not_awaited()

    @patch('apps.core.services.orthanc.studies_tags', new_callable=AsyncMock)
    def test_a_parent_the_creator_no_longer_sees_lends_nothing_and_requires_nothing(self, studies_tags):
        AlbumMembership.objects.filter(album=self.acquisition, user=self.curator).delete()

        response = self._get(reverse('dicomweb-studies'))

        self.assertEqual(response.status_code, 204)  # The token still works, on the algorithm album's own series (none).
        studies_tags.assert_not_awaited()

    @patch('apps.core.services.orthanc.series_of_study', new_callable=AsyncMock)
    def test_a_study_token_needs_its_creator_to_hold_can_download_on_the_parent(self, series_of_study):
        response = self._get(reverse('qido-series', kwargs={'study_uid': STUDY_UID}), token=STUDY_TOKEN)

        self.assertEqual(response.status_code, 401)
        series_of_study.assert_not_awaited()

    @patch('apps.core.services.orthanc.series_of_study', new_callable=AsyncMock)
    def test_the_parent_series_are_out_of_scope_for_a_creator_who_does_not_see_the_parent(self, series_of_study):
        AlbumMembership.objects.filter(album=self.acquisition, user=self.researcher).delete()

        response = self._get(reverse('qido-series', kwargs={'study_uid': STUDY_UID}), token=STUDY_TOKEN)

        self.assertEqual(response.status_code, 404)
        series_of_study.assert_not_awaited()


class TestStoringThroughASubAlbumToken(SubAlbumTokenTestCase):
    def test_a_segmentation_of_a_study_of_the_parent_lands_in_the_sub_album_only(self):
        """A write-only token needs no right on the parent album: it reads nothing."""
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=_stored('orthanc-seg')):
            response = self._stow(_multipart(SEG_UID, f'{SEG_UID}.1'))

        self.assertEqual(response.status_code, 200)
        seg = Series.objects.get(uid=SEG_UID)
        self.assertEqual((seg.study, list(seg.album_set.all())), (self.study, [self.algorithm]))
        self.assertEqual(list(self.acquisition.series.all()), [self.ct])

    def test_an_instance_of_the_parent_sent_again_is_accepted_but_not_linked(self):
        with (
            patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=_stored('orthanc-ct', status='AlreadyStored')),
            patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock) as delete,
        ):
            response = self._stow(_multipart(CT_UID, f'{CT_UID}.1'))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.algorithm.series.exists())
        delete.assert_not_awaited()

    def test_a_new_instance_of_a_series_of_the_parent_is_refused(self):
        with (
            patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=_stored('orthanc-ct')),
            patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock) as delete,
            self.assertLogs('apps.core.services.ingestion', level='WARNING'),
        ):
            response = self._stow(_multipart(CT_UID, f'{CT_UID}.99'))

        self.assertEqual(response.status_code, 409)
        failures = json.loads(response.content)['00081198']['Value']
        self.assertEqual([f['00081197']['Value'][0] for f in failures], [NOT_AUTHORIZED])
        self.assertFalse(self.algorithm.series.exists())
        # Removed from Orthanc: the parent's series is not changed through the sub-album.
        delete.assert_awaited_once_with('orthanc-instance')
