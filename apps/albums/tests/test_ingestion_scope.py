"""SEC-7 (#87): an upload only links an existing series the uploader may add to the album, and refuses UID collisions."""

import io
import uuid
from unittest.mock import AsyncMock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from apps.albums.models import Album, AlbumMembership, Project
from apps.core.models import Series, Study
from apps.core.services.ingestion import SeriesNotLinkable, link_stored_instance

User = get_user_model()

STORE_IN_ORTHANC = 'apps.core.services.ingestion.store_instance'
DELETE_FROM_ORTHANC = 'apps.core.services.ingestion.delete_orthanc_instance'
UPLOAD_IS_CANCELLED = 'apps.albums.views.albums.upload.upload_is_cancelled'

NEW_INSTANCE_ORTHANC_ID = 'orthanc-new-instance'


def _dicom_file(patient_id: str, study_uid: str, series_uid: str) -> SimpleUploadedFile:
    ds = Dataset()
    ds.PatientID = patient_id
    ds.PatientName = 'Test^Patient'
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = series_uid
    ds.SOPInstanceUID = f'{series_uid}.99'
    ds.SOPClassUID = '1.2.840.10008.5.1.4.1.1.7'
    ds.Modality = 'OT'
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    buffer = io.BytesIO()
    ds.save_as(buffer, enforce_file_format=True)
    return SimpleUploadedFile('instance.dcm', buffer.getvalue(), content_type='application/dicom')


def _stored(study_orthanc_id: str, series_orthanc_id: str, status: str = 'Success', instance_orthanc_id: str = NEW_INSTANCE_ORTHANC_ID) -> dict:
    """Orthanc's answer to POST /instances ("AlreadyStored" when the very same instance was already there)."""
    return {
        'ID': instance_orthanc_id,
        'ParentPatient': 'orthanc-patient',
        'ParentStudy': study_orthanc_id,
        'ParentSeries': series_orthanc_id,
        'Path': f'/instances/{instance_orthanc_id}',
        'Status': status,
    }


class IngestionScopeTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        project = Project.objects.create(name='Ingestion Project')
        cls.album = Album.objects.create(name='Target', category='acquisition', project=project)
        copyable = Album.objects.create(name='Copyable', category='acquisition', project=project)
        viewable = Album.objects.create(name='Viewable', category='acquisition', project=project)
        hidden = Album.objects.create(name='Hidden', category='acquisition', project=project)
        cls.target_series = cls._album_series(cls.album, 'target', '1.2.826.0.1.1')
        cls.copyable_series = cls._album_series(copyable, 'copyable', '1.2.826.0.1.2')
        cls.viewable_series = cls._album_series(viewable, 'viewable', '1.2.826.0.1.3')
        cls.hidden_series = cls._album_series(hidden, 'hidden', '1.2.826.0.1.4')

        cls.uploader = User.objects.create_user(username='uploader', password='x')
        AlbumMembership.objects.create(album=cls.album, user=cls.uploader, can_upload=True)
        AlbumMembership.objects.create(album=copyable, user=cls.uploader, can_copy_data=True)
        # A member of this album, so they can see it, but without the right to copy anything out of it.
        AlbumMembership.objects.create(album=viewable, user=cls.uploader)

    @staticmethod
    def _album_series(album: Album, key: str, study_uid: str) -> Series:
        study = Study.objects.create(orthanc_id=f'orthanc-study-{key}', uid=study_uid, patient_id=f'PAT-{key}')
        series = Series.objects.create(orthanc_id=f'orthanc-series-{key}', uid=f'{study_uid}.1', modality='CT', study=study)
        album.series.add(series)
        return series


class TestWebUploadSeriesScope(IngestionScopeTestCase):
    def setUp(self):
        # A server error must fail the assertions instead of being raised into the test.
        self.client = Client(raise_request_exception=False, headers={'X-Upload-ID': str(uuid.uuid4())})
        self.client.force_login(self.uploader)
        self.url = f'{reverse("upload_dicom", kwargs={"album_id": self.album.album_id})}?source=file'
        patcher = patch(DELETE_FROM_ORTHANC, new_callable=AsyncMock)
        self.delete_from_orthanc = patcher.start()
        self.addCleanup(patcher.stop)

    def _upload(self, dicom_file: SimpleUploadedFile, stored: dict):
        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, return_value=stored):
            return self.client.post(self.url, {'file-dicom-input': dicom_file})

    def _upload_instance_of(self, series: Series, status: str = 'Success'):
        """An instance of an existing series: same patient and UIDs, so Orthanc files it under that very series."""
        dicom_file = _dicom_file(series.study.patient_id, series.study.uid, series.uid)
        return self._upload(dicom_file, _stored(series.study.orthanc_id, series.orthanc_id, status))

    def _assert_accepted(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['type'], 'success')
        self.delete_from_orthanc.assert_not_awaited()

    def _assert_refused(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['type'], 'error')

    # Accepted uploads.

    def test_new_series_is_created_and_linked_to_the_album(self):
        response = self._upload(_dicom_file('PAT-new', '1.2.826.0.1.9', '1.2.826.0.1.9.1'), _stored('orthanc-study-new', 'orthanc-series-new'))

        self._assert_accepted(response)
        series = Series.objects.get(orthanc_id='orthanc-series-new')
        self.assertEqual((series.uid, series.study.orthanc_id, series.study.uid), ('1.2.826.0.1.9.1', 'orthanc-study-new', '1.2.826.0.1.9'))
        self.assertTrue(self.album.series.filter(pk=series.pk).exists())

    def test_instance_of_a_series_already_in_the_album_is_accepted(self):
        response = self._upload_instance_of(self.target_series)

        self._assert_accepted(response)

    def test_series_of_an_album_the_uploader_can_copy_from_is_linked(self):
        response = self._upload_instance_of(self.copyable_series)

        self._assert_accepted(response)
        self.assertTrue(self.album.series.filter(pk=self.copyable_series.pk).exists())

    def test_cancelled_upload_unlinks_only_the_series_it_added(self):
        """Cancelled once its files are ingested: the series the upload linked are unlinked, the one already in the album stays."""
        kept, copied = self.target_series, self.copyable_series
        files = [_dicom_file(s.study.patient_id, s.study.uid, s.uid) for s in (kept, copied)] + [_dicom_file('PAT-new', '1.2.826.0.1.9', '1.2.826.0.1.9.1')]
        stored = [_stored(s.study.orthanc_id, s.orthanc_id) for s in (kept, copied)] + [_stored('orthanc-study-new', 'orthanc-series-new')]

        # Not cancelled before each of the 3 files, cancelled when the upload ends.
        with patch(UPLOAD_IS_CANCELLED, new_callable=AsyncMock, side_effect=[False, False, False, True]), patch(STORE_IN_ORTHANC, new_callable=AsyncMock, side_effect=stored):
            response = self.client.post(self.url, {'file-dicom-input': files})

        self.assertEqual(response.status_code, 204)
        self.assertEqual(list(self.album.series.values_list('orthanc_id', flat=True)), [kept.orthanc_id])
        # The series this upload created is held by no album any more: deleted, so that it can be uploaded again. The copied
        # one stays in the album it was copied from.
        self.assertFalse(Series.objects.filter(orthanc_id='orthanc-series-new').exists())
        self.assertFalse(Study.objects.filter(orthanc_id='orthanc-study-new').exists())
        self.assertTrue(Album.objects.get(name='Copyable').series.filter(pk=copied.pk).exists())

    # Refused uploads: nothing is linked, and the instance this upload stored in Orthanc is removed again.

    def test_series_of_an_album_hidden_from_the_uploader_is_not_linked(self):
        response = self._upload_instance_of(self.hidden_series)

        self._assert_refused(response)
        self.assertFalse(self.album.series.filter(pk=self.hidden_series.pk).exists())
        self.delete_from_orthanc.assert_awaited_once_with(NEW_INSTANCE_ORTHANC_ID)

    def test_series_of_an_album_the_uploader_can_only_view_is_not_linked(self):
        response = self._upload_instance_of(self.viewable_series)

        self._assert_refused(response)
        self.assertFalse(self.album.series.filter(pk=self.viewable_series.pk).exists())
        self.delete_from_orthanc.assert_awaited_once_with(NEW_INSTANCE_ORTHANC_ID)

    def test_uid_collision_with_another_patient_is_refused_and_logged(self):
        """The UIDs of a series the uploader may copy, but another PatientID: Orthanc files the instance in a series
        of its own, which must not be mixed up with the other patient's, whatever the uploader's rights on it."""
        dicom_file = _dicom_file('PAT-other', self.copyable_series.study.uid, self.copyable_series.uid)

        with self.assertLogs('apps.core.services.ingestion', level='WARNING'):
            response = self._upload(dicom_file, _stored('orthanc-study-other', 'orthanc-series-other'))

        self._assert_refused(response)
        self.assertFalse(self.album.series.filter(pk=self.copyable_series.pk).exists())
        self.assertFalse(Study.objects.filter(orthanc_id='orthanc-study-other').exists())
        self.assertFalse(Series.objects.filter(orthanc_id='orthanc-series-other').exists())
        self.delete_from_orthanc.assert_awaited_once_with(NEW_INSTANCE_ORTHANC_ID)

    def test_uid_collision_between_two_files_of_one_upload_is_refused(self):
        """The second file reuses the UIDs of the first one for another patient: only the first series is created."""
        first = _dicom_file('PAT-1', '1.2.826.0.1.8', '1.2.826.0.1.8.1')
        second = _dicom_file('PAT-2', '1.2.826.0.1.8', '1.2.826.0.1.8.1')
        stored = [
            _stored('orthanc-study-p1', 'orthanc-series-p1', instance_orthanc_id='orthanc-instance-p1'),
            _stored('orthanc-study-p2', 'orthanc-series-p2', instance_orthanc_id='orthanc-instance-p2'),
        ]

        with patch(STORE_IN_ORTHANC, new_callable=AsyncMock, side_effect=stored):
            response = self.client.post(self.url, {'file-dicom-input': [first, second]})

        self.assertEqual((response.context['type'], response.context['success_count']), ('partial', 1))
        self.assertTrue(self.album.series.filter(orthanc_id='orthanc-series-p1').exists())
        self.assertFalse(Series.objects.filter(orthanc_id='orthanc-series-p2').exists())
        self.delete_from_orthanc.assert_awaited_once_with('orthanc-instance-p2')

    def test_refused_instance_that_was_already_in_orthanc_is_left_there(self):
        """Orthanc answers "AlreadyStored" for an instance it already had: this upload added nothing to remove."""
        response = self._upload_instance_of(self.hidden_series, status='AlreadyStored')

        self._assert_refused(response)
        self.assertFalse(self.album.series.filter(pk=self.hidden_series.pk).exists())
        self.delete_from_orthanc.assert_not_awaited()


class TestLinkExistingSeries(IngestionScopeTestCase):
    """``link_stored_instance`` itself, without parsing an uploaded file: who may link an existing series to the album."""

    async def _link(self, series: Series, uploader):
        dataset = Dataset()
        dataset.StudyInstanceUID, dataset.SeriesInstanceUID = series.study.uid, series.uid
        linked, _ = await link_stored_instance(dataset, _stored(series.study.orthanc_id, series.orthanc_id), self.album, uploader)
        return linked

    async def test_uploader_who_may_copy_data_out_of_an_album_holding_the_series_links_it(self):
        self.assertEqual(await self._link(self.copyable_series, self.uploader), self.copyable_series)
        self.assertTrue(await self.album.series.filter(pk=self.copyable_series.pk).aexists())

    async def test_group_granted_can_copy_data_is_honoured(self):
        group = await Group.objects.acreate(name='copiers')
        member = await User.objects.acreate_user(username='group_copier', password='x')
        await member.groups.aadd(group)
        await AlbumMembership.objects.acreate(album=await Album.objects.aget(name='Viewable'), group=group, can_copy_data=True)

        self.assertEqual(await self._link(self.viewable_series, member), self.viewable_series)

    async def test_steward_of_an_album_holding_the_series_links_it(self):
        steward = await User.objects.acreate_user(username='hidden_steward', password='x')
        await (await Album.objects.aget(name='Hidden')).stewards.aadd(steward)

        self.assertEqual(await self._link(self.hidden_series, steward), self.hidden_series)

    async def test_series_the_uploader_may_not_copy_is_refused(self):
        for series in (self.viewable_series, self.hidden_series):
            with self.subTest(series=series.orthanc_id), self.assertRaises(SeriesNotLinkable):
                await self._link(series, self.uploader)
        self.assertFalse(await self.album.series.filter(pk__in=[self.viewable_series.pk, self.hidden_series.pk]).aexists())

    async def test_dicomweb_token_without_uploader_only_links_series_of_its_album(self):
        self.assertEqual(await self._link(self.target_series, None), self.target_series)
        with self.assertRaises(SeriesNotLinkable):
            await self._link(self.copyable_series, None)
