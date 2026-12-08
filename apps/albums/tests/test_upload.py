import io
import uuid
import zipfile
from unittest.mock import AsyncMock, patch

import pydicom
import requests
from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from apps.albums.models import Album, AlbumMembership
from apps.albums.models.project import Project
from apps.albums.views.albums.upload import MemberTooLarge, _extract_member
from apps.core.services.ingestion import temporary_file


class TestDicomUpload(TestCase):
    @classmethod
    def setUpTestData(cls):
        # A user
        cls.user = User.objects.create_user(username='testuser', password='testpass')

        # A project
        cls.project = Project.objects.create(name='Test Project')
        cls.project.stewards.add(cls.user)

        # An album
        cls.album = Album.objects.create(
            name='Test Album',
            album_id='TEST1234',
            project=cls.project,
            public=True,
        )

        # A small fake DICOM file
        cls.valid_dicom_content = b'DICM' + b'\x00' * 128
        cls.valid_dicom_file = SimpleUploadedFile('test.dcm', cls.valid_dicom_content, content_type='application/dicom')

        # A fake ZIP file
        cls.valid_zip_content = b'PK\x03\x04'
        cls.valid_zip_file = SimpleUploadedFile('test.zip', cls.valid_zip_content, content_type='application/zip')

        # An invalid file
        cls.invalid_file = SimpleUploadedFile('test.txt', b'This is not a DICOM file', content_type='text/plain')
        cls.valid_dicom_file = cls.create_test_dicom_file()
        cls.valid_zip_file = cls.create_test_zip_file()

    @staticmethod
    def create_test_dicom_file():
        ds = Dataset()
        ds.file_meta = FileMetaDataset()
        ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds.file_meta.MediaStorageSOPClassUID = '1.2.840.10008.5.1.4.1.1.4'
        ds.file_meta.MediaStorageSOPInstanceUID = pydicom.uid.generate_uid()
        ds.file_meta.ImplementationClassUID = '1.3.6.1.4.1.19291.2.1'
        ds.file_meta.ImplementationVersionName = 'TEST'

        ds.PatientName = 'Test^Patient^DELETE'
        ds.PatientID = 'TEST123'
        ds.StudyInstanceUID = pydicom.uid.generate_uid()
        ds.SeriesInstanceUID = pydicom.uid.generate_uid()
        ds.SOPInstanceUID = pydicom.uid.generate_uid()
        ds.SOPClassUID = '1.2.840.10008.5.1.4.1.1.2'
        ds.StudyDate = '20240101'
        ds.StudyTime = '120000'
        ds.Modality = 'CT'
        ds.AccessionNumber = '12345'
        ds.StudyDescription = 'Test Study Description'
        ds.SeriesDate = '20240101'
        ds.SeriesTime = '120000'
        ds.SeriesDescription = 'Test Series'
        ds.Rows = 10
        ds.Columns = 10

        buffer = io.BytesIO()
        ds.save_as(buffer, write_like_original=False)

        return SimpleUploadedFile('test.dcm', buffer.getvalue(), content_type='application/dicom')

    @staticmethod
    def create_test_zip_file():
        """A ZIP file holding a valid DICOM file."""
        dicom_bytes = TestDicomUpload.create_test_dicom_file().read()

        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w') as zip_file:
            zip_file.writestr('test.dcm', dicom_bytes)

        return SimpleUploadedFile('test.zip', zip_buffer.getvalue(), content_type='application/zip')

    @staticmethod
    def create_test_corrupt_dicom_file():
        return SimpleUploadedFile('corrupted.dcm', b'invalid dicom', content_type='application/dicom')

    def setUp(self):
        self.client = Client(headers={'X-Upload-ID': str(uuid.uuid4())})

    def test_upload_requires_can_upload_permission(self):
        member = User.objects.create_user(username='no_upload', password='testpass')
        AlbumMembership.objects.create(album=self.album, user=member, can_upload=False)
        self.client.force_login(member)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

        response = self.client.post(url, {}, format='multipart')

        self.assertEqual(response.status_code, 403)

    def test_upload_allows_member_with_can_upload_permission(self):
        member = User.objects.create_user(username='can_upload', password='testpass')
        AlbumMembership.objects.create(album=self.album, user=member, can_upload=True)
        self.client.force_login(member)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

        response = self.client.post(url, {}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No files selected')

    def tearDown(self):
        """Deletes the test studies from Orthanc."""
        # The Orthanc the tests ran against (ORTHANC_URL): localhost locally, or a service container.
        orthanc_url = settings.ORTHANC['ORTHANC_URL'].rstrip('/')
        auth = (settings.ORTHANC['ORTHANC_USERNAME'], settings.ORTHANC['ORTHANC_PASSWORD'])
        try:
            response = requests.get(f'{orthanc_url}/studies', auth=auth, timeout=10)

            if response.status_code == 200:
                for study_id in response.json():
                    # The study details
                    detail_response = requests.get(f'{orthanc_url}/studies/{study_id}', auth=auth, timeout=10)

                    if detail_response.status_code == 200:
                        study = detail_response.json()
                        patient_name = study.get('PatientMainDicomTags', {}).get('PatientName', '')

                        if patient_name == 'Test^Patient^DELETE':
                            requests.delete(f'{orthanc_url}/studies/{study_id}', auth=auth, timeout=10)
        except Exception as e:
            print(f'❌ Erreur: {e}')

    def test_upload_single_dicom_file_success_drop(self):
        """A valid DICOM file is uploaded."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=drop'

        response = self.client.post(url, {'drop-dicom-input': self.valid_dicom_file}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'All files successfully uploaded')
        self.assertContains(response, '1 / 1')

    def test_upload_single_dicom_file_success_file(self):
        """A valid DICOM file is uploaded."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

        response = self.client.post(url, {'file-dicom-input': self.valid_dicom_file}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'All files successfully uploaded')
        self.assertContains(response, '1 / 1')

    def test_upload_single_dicom_file_success_dir(self):
        """A valid DICOM file is uploaded."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=dir'

        response = self.client.post(url, {'dir-dicom-input': self.valid_dicom_file}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'All files successfully uploaded')
        self.assertContains(response, '1 / 1')

    def test_upload_multiple_dicom_files_success_drop(self):
        """Several DICOM files are uploaded."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=drop'

        file1 = self.create_test_dicom_file()
        file2 = self.create_test_dicom_file()

        response = self.client.post(url, {'drop-dicom-input': [file1, file2]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'All files successfully uploaded')
        self.assertContains(response, '2 / 2')

    def test_upload_multiple_dicom_files_success_file(self):
        """Several DICOM files are uploaded."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

        file1 = self.create_test_dicom_file()
        file2 = self.create_test_dicom_file()

        response = self.client.post(url, {'file-dicom-input': [file1, file2]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'All files successfully uploaded')
        self.assertContains(response, '2 / 2')

    def test_upload_multiple_dicom_files_success_dir(self):
        """Several DICOM files are uploaded."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=dir'

        file1 = self.create_test_dicom_file()
        file2 = self.create_test_dicom_file()

        response = self.client.post(url, {'dir-dicom-input': [file1, file2]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'All files successfully uploaded')
        self.assertContains(response, '2 / 2')

    def test_upload_zip_file_success_drop(self):
        """A valid ZIP file is uploaded."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=drop'

        response = self.client.post(url, {'drop-dicom-input': self.valid_zip_file}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'All files successfully uploaded')
        self.assertContains(response, '1 / 1')

    def test_upload_zip_file_success_file(self):
        """A valid ZIP file is uploaded."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

        response = self.client.post(url, {'file-dicom-input': self.valid_zip_file}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'All files successfully uploaded')
        self.assertContains(response, '1 / 1')

    def test_upload_no_files_error_drop(self):
        """An error is returned when no file is selected."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=drop'

        response = self.client.post(url, {}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No files selected')

    def test_upload_no_files_error_file(self):
        """An error is returned when no file is selected."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

        response = self.client.post(url, {}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No files selected')

    def test_upload_no_files_error_dir(self):
        """An error is returned when no file is selected."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=dir'

        response = self.client.post(url, {}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No files selected')

    def test_upload_with_invalid_album_error(self):
        """A missing album returns 404."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': 'INVALID123'})

        response = self.client.post(url, {'file-dicom-input': self.valid_dicom_file}, format='multipart')

        self.assertEqual(response.status_code, 404)

    def test_upload_file_to_orthanc(self):
        """The upload to Orthanc is attempted."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

        with patch('apps.core.services.ingestion.store_instance', new_callable=AsyncMock) as mock_store:
            mock_store.return_value = {'ID': 'mock-id-123'}

            response = self.client.post(url, {'file-dicom-input': self.valid_dicom_file}, format='multipart')

            mock_store.assert_awaited_once()
            self.assertEqual(response.status_code, 200)

    def test_upload_partial_success_drop(self):
        """A partial upload is handled."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=drop'

        valid_file = self.create_test_dicom_file()
        corrupted_dcm = self.create_test_corrupt_dicom_file()

        response = self.client.post(url, {'drop-dicom-input': [valid_file, corrupted_dcm]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Some files could not be imported')
        self.assertContains(response, '1 / 2')

    def test_upload_partial_success_file(self):
        """A partial upload is handled."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

        valid_file = self.create_test_dicom_file()
        corrupted_dcm = self.create_test_corrupt_dicom_file()

        response = self.client.post(url, {'file-dicom-input': [valid_file, corrupted_dcm]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Some files could not be imported')
        self.assertContains(response, '1 / 2')

    def test_upload_partial_success_dir(self):
        """A partial folder upload is handled."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=dir'

        valid_file = self.create_test_dicom_file()
        corrupted_dcm = self.create_test_corrupt_dicom_file()

        response = self.client.post(url, {'dir-dicom-input': [valid_file, corrupted_dcm]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Some files could not be imported')
        self.assertContains(response, '1 / 2')

    def test_upload_total_failure_drop(self):
        """A partial upload is handled."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=drop'

        corrupted_dcm = self.create_test_corrupt_dicom_file()

        response = self.client.post(url, {'drop-dicom-input': [corrupted_dcm]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No files could be imported')
        self.assertContains(response, '0 / 1')

    def test_upload_total_failure_file(self):
        """A partial upload is handled."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

        corrupted_dcm = self.create_test_corrupt_dicom_file()

        response = self.client.post(url, {'file-dicom-input': [corrupted_dcm]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No files could be imported')
        self.assertContains(response, '0 / 1')

    def test_upload_total_failure_dir(self):
        """A partial upload is handled."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=dir'

        corrupted_dcm = self.create_test_corrupt_dicom_file()

        response = self.client.post(url, {'dir-dicom-input': [corrupted_dcm]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No files could be imported')
        self.assertContains(response, '0 / 1')

    def test_retry_all_files_drop(self):
        """The Retry All button works."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=drop'

        valid_file = self.create_test_dicom_file()
        corrupted_dcm = self.create_test_corrupt_dicom_file()

        response = self.client.post(url, {'drop-dicom-input': [valid_file, corrupted_dcm]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Some files could not be imported')
        self.assertContains(response, 'onclick="retryAllFiles()"')
        self.assertContains(response, '1 / 2')
        self.assertContains(response, 'Retry All')

    def test_retry_all_files_file(self):
        """The Retry All button works."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

        valid_file = self.create_test_dicom_file()
        corrupted_dcm = self.create_test_corrupt_dicom_file()

        response = self.client.post(url, {'file-dicom-input': [valid_file, corrupted_dcm]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Some files could not be imported')
        self.assertContains(response, 'onclick="retryAllFiles()"')
        self.assertContains(response, '1 / 2')
        self.assertContains(response, 'Retry All')

    def test_retry_all_files_dir(self):
        """The Retry All button works."""
        self.client.force_login(self.user)
        url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=dir'

        valid_file = self.create_test_dicom_file()
        corrupted_dcm = self.create_test_corrupt_dicom_file()

        response = self.client.post(url, {'dir-dicom-input': [valid_file, corrupted_dcm]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Some files could not be imported')
        self.assertContains(response, 'onclick="retryAllFiles()"')
        self.assertContains(response, '1 / 2')
        self.assertContains(response, 'Retry All')


class TestUploadSizeCap(TestCase):
    """UPLOAD_MAX_INSTANCE_SIZE bounds one instance, as a file or as a ZIP member (F6 of the 2026-11-07 assessment): a ZIP bomb is
    refused on the size its header declares, before a byte is decompressed. Orthanc is mocked: nothing here reaches it."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='capped', password='testpass')
        project = Project.objects.create(name='Cap Project')
        project.stewards.add(cls.user)
        cls.album = Album.objects.create(name='Cap Album', album_id='CAP12345', project=project)

    def setUp(self):
        self.client = Client(headers={'X-Upload-ID': str(uuid.uuid4())})
        self.client.force_login(self.user)
        self.url = reverse('upload_dicom', kwargs={'album_id': self.album.album_id}) + '?source=file'

    @staticmethod
    def _zip(*members: tuple[str, bytes]) -> SimpleUploadedFile:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in members:
                archive.writestr(name, content)
        return SimpleUploadedFile('upload.zip', buffer.getvalue(), content_type='application/zip')

    @override_settings(UPLOAD_MAX_INSTANCE_SIZE=1024 * 1024)
    def test_a_zip_member_above_the_cap_is_refused_before_being_decompressed(self):
        bomb = self._zip(('bomb.dcm', b'\0' * (2 * 1024 * 1024)))  # a few KB compressed, 2 MB declared
        self.assertLess(bomb.size, 64 * 1024)

        with (
            patch('apps.core.services.ingestion.store_instance', new_callable=AsyncMock) as store,
            patch('apps.albums.views.albums.upload.temporary_file', wraps=temporary_file) as extracted,
        ):
            response = self.client.post(self.url, {'file-dicom-input': bomb}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'File too large: an instance may weigh 0 GB at most.')
        self.assertContains(response, 'bomb.dcm')
        self.assertContains(response, '0 / 1')
        store.assert_not_awaited()
        extracted.assert_not_called()

    @override_settings(UPLOAD_MAX_INSTANCE_SIZE=1024 * 1024)
    def test_the_other_members_of_the_archive_are_still_ingested(self):
        dicom = TestDicomUpload.create_test_dicom_file().read()
        archive = self._zip(('bomb.dcm', b'\0' * (2 * 1024 * 1024)), ('ok.dcm', dicom), ('folder/', b''))
        stored = {'ID': 'orthanc-instance', 'ParentPatient': 'p', 'ParentStudy': 'orthanc-study', 'ParentSeries': 'orthanc-series', 'Status': 'Success'}
        sent = []

        async def store(member):
            member.seek(0)  # as orthanc.post_instance does; read now: the extracted member is closed once ingested
            sent.append(member.read())
            return stored

        with patch('apps.core.services.ingestion.store_instance', side_effect=store):
            response = self.client.post(self.url, {'file-dicom-input': archive}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '1 / 2')
        self.assertContains(response, 'bomb.dcm')
        self.assertEqual(sent, [dicom])
        self.assertTrue(self.album.series.filter(orthanc_id='orthanc-series').exists())

    @override_settings(UPLOAD_MAX_INSTANCE_SIZE=100)
    def test_a_plain_file_above_the_cap_is_refused_without_being_parsed(self):
        dicom = TestDicomUpload.create_test_dicom_file()
        self.assertGreater(dicom.size, 100)

        with patch('apps.core.services.ingestion.store_instance', new_callable=AsyncMock) as store:
            response = self.client.post(self.url, {'file-dicom-input': dicom}, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'File too large')
        self.assertContains(response, '0 / 1')
        store.assert_not_awaited()

    @override_settings(UPLOAD_MAX_INSTANCE_SIZE=10)
    def test_extract_member_refuses_a_member_declared_above_the_cap(self):
        with zipfile.ZipFile(io.BytesIO(self._zip(('big.dcm', b'x' * 11)).read())) as archive, self.assertRaises(MemberTooLarge):
            _extract_member(archive, archive.infolist()[0])

    def test_extract_member_rewinds_the_member(self):
        with zipfile.ZipFile(io.BytesIO(self._zip(('small.dcm', b'DICM')).read())) as archive, _extract_member(archive, archive.infolist()[0]) as member:
            self.assertEqual(member.read(), b'DICM')
