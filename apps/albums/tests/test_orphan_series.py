"""A series no album holds any more is deleted from Isengard (never from Orthanc), so that it can be uploaded again."""

import io
import uuid
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from apps.albums.models import Album, Project, Token
from apps.core.models import Series, Study

User = get_user_model()

STORE_IN_ORTHANC = 'apps.core.services.ingestion.store_instance'
DELETE_FROM_ORTHANC = 'apps.core.services.orthanc.delete_instance'


class OrphanSeriesTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.steward = User.objects.create_user(username='steward', password='x')
        cls.project = Project.objects.create(name='Project')
        cls.project.stewards.add(cls.steward)
        cls.other_project = Project.objects.create(name='Other project')

        cls.album = Album.objects.create(name='Album', category='acquisition', project=cls.project)
        cls.sub_album = Album.objects.create(name='Sub-album', category='human', project=cls.project, parent=cls.album)
        cls.sibling = Album.objects.create(name='Sibling', category='human', project=cls.project)
        cls.foreign = Album.objects.create(name='Foreign', category='acquisition', project=cls.other_project)

        cls.study = Study.objects.create(orthanc_id='orthanc-study', uid='1.2.826.0.2.1', patient_id='PAT')
        # Only in the album.
        cls.own = cls._series('own', 1, cls.album)
        # In the album and in another album of the project.
        cls.shared = cls._series('shared', 2, cls.album, cls.sibling)
        # Only in the sub-album, deleted with the album.
        cls.nested = cls._series('nested', 3, cls.sub_album)
        # In the album and in an album of another project.
        cls.exported = cls._series('exported', 4, cls.album, cls.foreign)

    @classmethod
    def _series(cls, key: str, number: int, *albums: Album) -> Series:
        series = Series.objects.create(orthanc_id=f'orthanc-series-{key}', uid=f'{cls.study.uid}.{number}', modality='MR', study=cls.study)
        for album in albums:
            album.series.add(series)
        return series

    def setUp(self):
        self.client.force_login(self.steward)
        patcher = patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
        self.delete_from_orthanc = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.delete_from_orthanc.assert_not_awaited()

    def _remove(self, album: Album, *series: Series):
        query = urlencode({'selected_series': ','.join(s.uid for s in series)})
        response = self.client.delete(f'{reverse("remove_series_from_album", kwargs={"album_id": album.album_id})}?{query}')
        self.assertEqual(response.status_code, 200)
        return response

    def _remaining(self) -> set[str]:
        return set(Series.objects.values_list('orthanc_id', flat=True))


class TestRemoveSeries(OrphanSeriesTestCase):
    def test_series_removed_from_its_only_album_is_deleted(self):
        self._remove(self.album, self.own)

        self.assertFalse(Series.objects.filter(pk=self.own.pk).exists())
        # The study still has series in albums.
        self.assertTrue(Study.objects.filter(pk=self.study.pk).exists())

    def test_toast_counts_series_and_studies(self):
        response = self._remove(self.album, self.own, self.shared)

        self.assertContains(response, '2 series (1 study) removed from Album.')

    def test_series_still_held_by_another_album_is_kept(self):
        self._remove(self.album, self.shared)

        self.assertTrue(self.sibling.series.filter(pk=self.shared.pk).exists())

    def test_study_left_without_series_is_deleted_with_its_tokens(self):
        study = Study.objects.create(orthanc_id='orthanc-study-alone', uid='1.2.826.0.2.2')
        series = Series.objects.create(orthanc_id='orthanc-series-alone', uid='1.2.826.0.2.2.1', modality='CT', study=study)
        self.album.series.add(series)
        token = Token.objects.create(hash_token='h', album=self.album, study=study, created_by=self.steward, expiration_date='2099-01-01T00:00Z')

        self._remove(self.album, series)

        self.assertFalse(Study.objects.filter(pk=study.pk).exists())
        self.assertFalse(Token.objects.filter(pk=token.pk).exists())

    def test_removed_series_can_be_uploaded_again(self):
        self._remove(self.album, self.own)

        stored = {'ID': 'orthanc-instance', 'ParentStudy': self.study.orthanc_id, 'ParentSeries': self.own.orthanc_id, 'Status': 'AlreadyStored'}
        url = f'{reverse("upload_dicom", kwargs={"album_id": self.album.album_id})}?source=file'
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=stored):
            response = self.client.post(url, {'file-dicom-input': _dicom_file(self.study, self.own.uid)}, headers={'X-Upload-ID': str(uuid.uuid4())})

        self.assertEqual(response.context['type'], 'success')
        self.assertTrue(self.album.series.filter(orthanc_id=self.own.orthanc_id).exists())


class TestDeleteAlbumAndProject(OrphanSeriesTestCase):
    def test_deleting_an_album_deletes_the_series_only_it_and_its_sub_albums_hold(self):
        response = self.client.post(reverse('delete_album', kwargs={'album_id': self.album.album_id}))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._remaining(), {self.shared.orthanc_id, self.exported.orthanc_id})

    def test_deleting_a_project_deletes_the_series_no_other_project_holds(self):
        response = self.client.post(reverse('delete_project', kwargs={'project_id': self.project.pk}))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._remaining(), {self.exported.orthanc_id})
        self.assertTrue(Study.objects.filter(pk=self.study.pk).exists())


def _dicom_file(study: Study, series_uid: str) -> SimpleUploadedFile:
    ds = Dataset()
    ds.PatientID = study.patient_id
    ds.PatientName = 'Test^Patient'
    ds.StudyInstanceUID = study.uid
    ds.SeriesInstanceUID = series_uid
    ds.SOPInstanceUID = f'{series_uid}.99'
    ds.SOPClassUID = '1.2.840.10008.5.1.4.1.1.4'
    ds.Modality = 'MR'
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    buffer = io.BytesIO()
    ds.save_as(buffer, enforce_file_format=True)
    return SimpleUploadedFile('instance.dcm', buffer.getvalue(), content_type='application/dicom')
